"""Review and release a file produced by a single-use, offline studio container."""

import asyncio
import base64
import hashlib
import hmac
import io
import json
import re
import tempfile
import zipfile
from pathlib import Path
from typing import Annotated, Literal
from uuid import UUID

from defusedxml import ElementTree
from lxml import etree
from pydantic import Field

from app.authz.org_context import OrgContext
from app.config import settings
from app.database import async_session, tenant_session
from app.schemas.document_editing import MAX_EDIT_BYTES, EditorInput, Sha256
from app.services import verified_skill
from app.services.artifacts import (
    document_engine,
    document_properties,
    hangul,
    office_checks,
    office_fields,
)
from app.services.document_studio import (
    SKILLS,
    calculated,
    hangul_layout,
    sheet_thresholds,
    sources,
)
from app.services.document_studio.sources import AuthorReceipt, SourceError


class Project(EditorInput):
    studio: Literal[2]
    kind: Literal["hwpx", "xlsx", "pptx"]
    title: str = Field(pattern=r"^[가-힣a-zA-Z0-9][가-힣a-zA-Z0-9 _()-]{0,79}$")
    program: str = Field(pattern=r"^[a-zA-Z0-9_-]{1,64}\.py$")
    parts: list[Annotated[str, Field(pattern=r"^[a-zA-Z0-9_-]{1,64}\.py$")]] = Field(
        default_factory=list, max_length=24
    )
    inputs: list[str] = Field(default_factory=list, max_length=64)
    review: Sha256 | None = None


def program(path: Path) -> bytes:
    if path.parent.is_symlink() or path.is_symlink() or not path.is_file():
        raise SourceError("작업 폴더 안의 제작 코드를 확인해 주세요.")
    with path.open("rb") as file:
        data = file.read(512 * 1024 + 1)
    if not 0 < len(data) <= 512 * 1024:
        raise SourceError("제작 코드가 비어 있거나 실행 용량을 초과했습니다.")
    return data


def assemble(work: Path, job: Project) -> bytes:
    names = [job.program, *job.parts]
    if len(names) != len(set(names)):
        raise SourceError("분할 제작 코드의 파일명이 중복됩니다.")
    chunks = []
    total = 0
    for name in names:
        chunk = program(work / name)
        total += len(chunk) + int(bool(chunks))
        if total > 512 * 1024:
            raise SourceError("제작 코드의 전체 용량을 초과했습니다.")
        chunks.append(chunk)
    return b"\n".join(chunks)


def check_layout(pages: list[dict]) -> None:
    if not pages:
        raise SourceError("한글 문서를 다시 열지 못했습니다.")
    problems = []
    for page in pages:
        issues = set(page.get("issues", []))
        if "image_overlap" in issues:
            problems.append(f"{page['page']}쪽 그림 겹침. 캡션을 앞에 놓고 그림을 맨 끝에 두세요.")
        if "cell_text_overlap" in issues:
            problems.append(
                f"{page['page']}쪽 표 안의 문단이 겹칩니다. 제목과 설명을 다른 열에 넣으세요."
            )
        if "page_overflow" in issues:
            problems.append(f"{page['page']}쪽 인쇄 영역을 넘습니다. 표나 본문을 나눠 주세요.")
        if "table_overlap" in issues:
            problems.append(f"{page['page']}쪽 표와 문장이 겹칩니다. 표 앞뒤에 여백을 두세요.")
        if "body_clip" in issues:
            if page["page"] == 1:
                problems.append(
                    "출력 1쪽 하단이 잘립니다. 표지가 있으면 cover를 고치세요. "
                    "사진과 핵심 숫자를 함께 넣었다면 사진을 유지하고 figures와 figures_note를 "
                    "다음 쪽 본문으로 옮기세요. 표지 다음 page(1)은 출력 2쪽입니다. "
                    "표지가 없으면 첫 쪽의 표나 문단을 나누세요."
                )
            else:
                problems.append(f"출력 {page['page']}쪽 본문이 잘립니다. 표나 문단을 나눠 주세요.")
        if "placeholder" in issues:
            problems.append(f"{page['page']}쪽 빈칸 기호를 '미정'이나 '확인 필요'로 적어 주세요.")
        if "duplicate_unit" in issues:
            problems.append(f"{page['page']}쪽 단위 중복. unit에 단위명만 넣으세요.")
    if problems:
        raise SourceError(" ".join(problems[:8]) + " 저장하지 않았습니다. 수정 후 다시 검사하세요.")


def strip_printer_settings(data: bytes) -> bytes:
    """Remove the optional printer profile shipped by the default slide template."""
    filename = "ppt/printerSettings/printerSettings1.bin"
    with zipfile.ZipFile(io.BytesIO(data)) as package:
        if filename not in package.namelist():
            return data
        if (
            len(package.infolist()) > 2000
            or sum(i.file_size for i in package.infolist()) > 64 * 1024**2
        ):
            raise ValueError("Oversized presentation")
        output = io.BytesIO()
        with zipfile.ZipFile(output, "w") as clean:
            for entry in package.infolist():
                if entry.filename == filename:
                    continue
                content = package.read(entry)
                if entry.filename == "ppt/_rels/presentation.xml.rels":
                    content = re.sub(
                        rb'<Relationship [^>]*Type="[^"]+/printerSettings" '
                        rb'Target="printerSettings/printerSettings1.bin"\s*/>',
                        b"",
                        content,
                    )
                elif entry.filename == "[Content_Types].xml":
                    content = re.sub(
                        rb'<Default Extension="bin" ContentType="[^"]+printerSettings"\s*/>',
                        b"",
                        content,
                    )
                clean.writestr(entry, content)
    return output.getvalue()


def reflow_cover(root) -> bool:
    """Keep the studio's zero-height date and publisher visible above a cover photograph."""
    end = next((i for i, p in enumerate(root) if p.get("pageBreak") == "1"), 0)
    if end < 3:
        return False
    spacer, picture, footer = root[end - 3 : end]
    rect = footer.find("./{*}run/{*}rect[@textWrap='IN_FRONT_OF_TEXT']")
    if (
        rect is None
        or picture.find("./{*}run/{*}pic") is None
        or any(n.text for n in footer.findall("./{*}run/{*}t"))
        or len(footer.findall("./{*}run/*")) != 2
        or rect.find("./{*}pos[@vertRelTo='PAPER'][@allowOverlap='1'][@treatAsChar='0']") is None
    ):
        return False
    lines = rect.findall("./{*}drawText/{*}subList[@vertAlign='BOTTOM'][@textHeight='0']/{*}p")
    if len(lines) != 2 or any(
        len(p.findall("./{*}run/*")) != 1
        or (text := p.find("./{*}run/{*}t")) is None
        or not hangul.plain_text(text)
        for p in lines
    ):
        return False
    date, issuer = ["".join(p.itertext()).strip() for p in lines]
    if not issuer or not re.fullmatch(r"\d{4}[.년]\s*\d{1,2}[.월](?:\s*\d{1,2}[.일])?", date):
        return False
    index = end - 2
    if (
        len(spacer.findall("./{*}run/*")) == 1
        and spacer.find("./{*}run/{*}t") is not None
        and not "".join(spacer.itertext()).strip()
        and not list(spacer.iterfind(".//{*}ctrl"))
    ):
        root.remove(spacer)
        index -= 1
    root.remove(footer)
    for i, line in enumerate(lines):
        root.insert(index + i, line)
    return True


def inspect(data: bytes, kind: str) -> tuple[bytes, dict]:
    if not 0 < len(data) <= MAX_EDIT_BYTES:
        raise ValueError
    if kind == "hwpx":
        with zipfile.ZipFile(io.BytesIO(data)) as archive:
            names = archive.namelist()
            if (
                len(names) != len(set(names))
                or len(names) > 2000
                or any(
                    n.startswith("/")
                    or ".." in n.split("/")
                    or "\\" in n
                    or n.lower().endswith((".exe", ".js", ".ole", ".bin"))
                    for n in names
                )
            ):
                raise ValueError
        root, parts = hangul.section(data)
        if not root.findall("{*}p"):
            raise ValueError
        with zipfile.ZipFile(io.BytesIO(data)) as z:
            xml = etree.fromstring(
                z.read(hangul.SECTION), etree.XMLParser(resolve_entities=False, no_network=True)
            )
        moved = reflow_cover(xml)
        if hangul_layout.fit(xml, parts.get("Contents/header.xml")) or moved:
            rendered = etree.tostring(xml, encoding="UTF-8", xml_declaration=True, standalone=True)
            root = ElementTree.fromstring(rendered)
            data = document_properties.replace_parts(data, {hangul.SECTION: rendered})
        stats = {
            "paragraphs": len(root.findall("{*}p")),
            "tables": len(root.findall(".//{*}tbl")),
            "pictures": len(root.findall(".//{*}pic")),
            "characters": sum(
                len("".join(node.itertext()).strip()) for node in root.findall(".//{*}t")
            ),
        }
        return document_properties.hangul(data, parts["version.xml"]), stats
    if kind == "pptx":
        data = strip_printer_settings(data)
    parts = office_checks.read_package(data)
    if b"macroEnabled" in parts["[Content_Types].xml"] or any(
        "/activeX/" in name or "/externalLinks/" in name for name in parts
    ):
        raise ValueError
    if kind == "pptx":
        slides = office_fields.slides(parts, kind)
        if not slides:
            raise ValueError
        for name, payload in parts.items():
            if name.startswith("ppt/embeddings/"):
                if not name.endswith(".xlsx"):
                    raise ValueError
                office_checks.read_package(payload)
        stats = {"slides": len(slides)}
    else:
        refreshed = calculated.populate(data, parts)
        if refreshed is not data:
            data = refreshed
            parts = office_checks.read_package(data)
        sheets = ElementTree.fromstring(parts["xl/workbook.xml"]).findall(".//{*}sheet")
        cells = formulas = uncached = 0
        for name, content in parts.items():
            if re.fullmatch(r"xl/worksheets/sheet\d+\.xml", name):
                sheet = ElementTree.fromstring(content)
                sheet_thresholds.check(sheet)
                for cell in sheet.iterfind(".//{*}c"):
                    cells += 1
                    if cell.get("t") == "e":
                        raise SourceError("계산 오류가 있는 셀을 수정해 주세요.")
                    if cell.find("{*}f") is not None:
                        formulas += 1
                        uncached += not cell.findtext("{*}v")
        if not sheets or not cells:
            raise ValueError
        stats = {"sheets": len(sheets), "cells": cells, "formulas": formulas, "uncached": uncached}
    stats["charts"] = sum(bool(re.fullmatch(r"(xl|ppt)/charts/chart\d+\.xml", n)) for n in parts)
    return document_properties.office(data, parts), stats


def check(data: bytes, name: str, receipt: AuthorReceipt):
    if name != receipt.name or hashlib.sha256(data).hexdigest() != receipt.digest:
        raise ValueError("Different output")
    inspect(data, receipt.kind)


def review_key(cid: UUID, receipt: AuthorReceipt) -> str:
    if not settings.jwt_secret:
        raise SourceError("검토 서명 설정이 필요합니다.")
    message = f"studio-review:{cid}:{receipt.model_dump_json()}".encode()
    return hmac.digest(settings.jwt_secret.encode(), message, "sha256").hex()


def review_file(cid: UUID, work: Path, data: bytes, receipt: AuthorReceipt) -> str:
    key = review_key(cid, receipt)
    with tempfile.NamedTemporaryFile(dir=work) as tmp:
        tmp.write(data)
        tmp.flush()
        Path(tmp.name).replace(work / (key + ".preview"))
    return key


async def create(
    ctx: OrgContext,
    cid: UUID,
    slug: str,
    root: Path,
    run: str,
    job: Project,
    *,
    inline_code: bytes | None = None,
) -> str:
    if SKILLS[slug] != job.kind or not document_engine.enabled("studio"):
        raise SourceError("원본 스킬 전용 실행 환경을 확인해 주세요.")
    names = set(job.inputs)
    if len(names) != len(job.inputs) or any(
        not re.fullmatch(r"[^/\\\x00-\x1f]{1,180}\.(xlsx|hwpx|pptx|png|jpe?g|csv|txt|md)", n, re.I)
        for n in names
    ):
        raise SourceError("같은 대화에서 만든 입력 파일의 이름과 확장자를 확인해 주세요.")
    work = root / ".moldy-work"
    if inline_code is not None:
        if work.is_symlink() or not 0 < len(inline_code) <= 512 * 1024:
            raise SourceError("문서 초안과 작업 폴더를 확인하세요.")
        work.mkdir(exist_ok=True)
        code = inline_code
    else:
        code = await asyncio.to_thread(assemble, work, job)
    pinned = document_engine.image("studio")
    async with tenant_session(ctx, maker=async_session) as db:
        refs, raw = await sources.read_inputs(db, ctx, cid, names, lock=False)
    name = job.title + "." + job.kind
    if job.review:
        path = work / (job.review + ".preview")
        if path.is_symlink() or not path.is_file() or path.stat().st_size > MAX_EDIT_BYTES:
            raise SourceError("검토본을 찾을 수 없습니다. review를 빼고 다시 검사하세요.")
        data = await asyncio.to_thread(path.read_bytes)
        if (
            job.kind == "xlsx"
            and calculated.populate(data, office_checks.read_package(data)) != data
        ):
            raise SourceError("계산 결과가 빠진 검토본입니다. review를 제거하고 다시 검사하세요.")
        stats = None
    else:
        assets = {n: base64.b64encode(blob).decode() for n, blob in raw.items()}
        result = await document_engine.run("author", job.kind, "studio", code, assets=assets)
        if result.startswith(b"DIAGNOSTIC\n"):
            raise SourceError(
                "격리 실행 오류 (출력은 참고 자료) " + result[11:1411].decode(errors="replace")
            )
        data, stats = await asyncio.to_thread(inspect, result, job.kind)
    receipt = AuthorReceipt(
        studio_receipt=2,
        name=name,
        kind=job.kind,
        sources=refs,
        image=pinned,
        digest=hashlib.sha256(data).hexdigest(),
        program=hashlib.sha256(code).hexdigest(),
    )
    if not job.review:
        if stats and stats.get("uncached"):
            issues = calculated.formula_issues(office_checks.read_package(data))
            detail = f"지원하지 않는 수식이 있는 셀은 {', '.join(issues)}입니다. " if issues else ""
            raise SourceError(
                detail + "수식 결과가 비어 있습니다. 단일 시트에서 숫자를 셀에 두고 "
                "C7*D7, SUM(E7:E9), IFERROR(E7/$E$10,0) 형태를 사용하세요. "
                "계산 엔진이나 폴더를 검색할 필요가 없습니다."
            )
        if job.kind == "hwpx" and stats is not None:
            pages = json.loads(await document_engine.run("layout", job.kind, "studio", data))
            check_layout(pages)
            stats["rendered_pages"] = len(pages)
            stats["check_sparse"] = [p["page"] for p in pages if p["check_sparse"]]
            stats["pages"] = pages[:20]
        key = await asyncio.to_thread(review_file, cid, work, data, receipt)
        next_step = "검토 후 같은 계획에 review를 넣어 다시 실행해야 저장됩니다."
        if inline_code is not None:
            from app.services.document_studio.chat_draft import Draft, encode_id

            token = Draft(job, code).key(str(cid))
            next_step = (
                "검토 후 저장 승인 요청 명령은 "
                f"python scripts/prepare.py --input draft-{token}-{encode_id(key)}"
            )
        return json.dumps(
            {
                "review": encode_id(key) if inline_code is not None else key,
                "structure": stats,
                "published": False,
                "next": next_step,
            },
            ensure_ascii=False,
        )
    proof = receipt.model_dump_json()
    if not hmac.compare_digest(review_key(cid, receipt), job.review):
        raise SourceError("입력·코드·검토본이 달라졌습니다. review를 빼고 다시 검사하세요.")
    async with tenant_session(ctx, maker=async_session) as db:
        await sources.recheck(db, ctx, cid, receipt)
        await asyncio.to_thread(verified_skill.persist, data, root / name, run, proof)
    return json.dumps(
        {"file": name, "structure_checked": True, "published": True}, ensure_ascii=False
    )
