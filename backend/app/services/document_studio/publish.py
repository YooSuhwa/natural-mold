"""Bind a studio package to the same approval, artifact and replay path as verified-document."""

import asyncio
import json
import zipfile
from pathlib import Path
from uuid import UUID

from fastapi import HTTPException
from pydantic import ValidationError

from app.authz.org_context import OrgContext
from app.config import settings
from app.database import async_session, tenant_session
from app.exceptions import AppError
from app.services import verified_skill
from app.services.artifacts import document_engine
from app.services.document_studio import SKILLS, deck, report, sources, workbook
from app.services.document_studio.models import Analysis, Draft, Report
from app.services.document_studio.sources import Receipt, SourceError


def enabled(slug: str) -> bool:
    if slug not in SKILLS or not document_engine.enabled(SKILLS[slug]):
        return False
    if slug == "xlsx-studio":
        return settings.document_sheet_charts_enabled
    return slug == "hwpx-studio" or settings.document_slide_charts_enabled


def check(data: bytes, name: str, receipt: Receipt):
    doc = receipt.draft.document
    title = receipt.draft.title
    if name != title + "." + doc.kind or sources.filenames(doc) != set(receipt.sources):
        raise ValueError("Incorrect studio output")
    if isinstance(doc, Analysis):
        workbook.check(data, title, doc)
    elif receipt.sheet is None:
        raise ValueError("Missing workbook")
    elif isinstance(doc, Report):
        report.check(data, title, doc, receipt.sheet, receipt.pictures.get("report"))
    elif receipt.brief:
        deck.check(data, doc, receipt.brief, receipt.sheet, receipt.pictures)
    else:
        raise ValueError("Missing report")


async def build(receipt: Receipt, pictures: dict[str, bytes]) -> bytes:
    doc = receipt.draft.document
    title = receipt.draft.title
    if isinstance(doc, Analysis):
        return await asyncio.to_thread(workbook.render, title, doc)
    if receipt.sheet is None:
        raise SourceError("원본 엑셀 파일을 선택해 주세요.")
    if isinstance(doc, Report):
        if doc.focus not in {r[0] for r in receipt.sheet.rows}:
            raise SourceError("엑셀 파일의 첫 열에 있는 항목 이름을 focus에 입력해 주세요.")
        return await report.build(title, doc, receipt.sheet, pictures.get("report"))
    if receipt.brief is None:
        raise SourceError("원본 보고서를 선택해 주세요.")
    return await deck.build(title, doc, receipt.brief, receipt.sheet, pictures)


async def publish(ctx: OrgContext, cid: UUID, slug: str, root: Path, run: str, payload: str) -> str:
    try:
        if not run or not enabled(slug) or len(payload.encode()) > 32768:
            return "Error: 이 채팅에서는 문서 스튜디오를 사용할 수 없습니다."
        try:
            from app.services.document_studio import authored

            if payload.startswith("draft-"):
                from app.services.document_studio.chat_draft import prepare

                try:
                    draft_text = prepare(slug, payload)
                except ValueError:
                    return "Error: 이 대화의 초안 ID와 문서 형식을 확인하세요."
                return await authored.create(
                    ctx, cid, slug, root, run, draft_text.job, inline_code=draft_text.code
                )
            parsed = json.loads(payload)
            if isinstance(parsed, dict) and parsed.get("studio") == 2:
                return await authored.create(
                    ctx, cid, slug, root, run, authored.Project.model_validate_json(payload)
                )
            draft = Draft.model_validate_json(payload)
        except ValidationError as exc:
            paths = set()
            for error in exc.errors(include_input=False, include_url=False):
                key = ".".join(map(str, error["loc"]))
                if error["type"] == "string_too_long":
                    key += f" ({(error.get('ctx') or {}).get('max_length')}자 이내)"
                paths.add(key)
            return "Error: 스킬의 입력 형식을 확인해 주세요. " + ", ".join(sorted(paths))[:180]
        kind = draft.document.kind
        if SKILLS[slug] != kind:
            return "Error: 파일 형식과 일치하는 스킬을 사용해 주세요."
        pinned = document_engine.image(kind)
        path = root / (draft.title + "." + kind)
        async with tenant_session(ctx, maker=async_session) as db:
            receipt, pictures = await sources.load(db, ctx, cid, draft, lock=False)
        proof = receipt.model_dump_json()
        if not await asyncio.to_thread(verified_skill.recover, path, run, proof):
            data = await build(receipt, pictures)
            async with tenant_session(ctx, maker=async_session) as db:
                await sources.recheck(db, ctx, cid, receipt)
                if not enabled(slug) or pinned != document_engine.image(kind):
                    raise SourceError("문서 엔진이 바뀌었습니다. 다시 시도해 주세요.")
                await asyncio.to_thread(verified_skill.persist, data, path, run, proof)
        return json.dumps(
            {"file": path.name, "checked": True, "sources": sorted(receipt.sources)},
            ensure_ascii=False,
        )
    except SourceError as exc:
        return "Error: " + str(exc)
    except (HTTPException, AppError):
        return "Error: 이 대화의 파일에 접근할 수 없거나 문서 엔진이 검사를 끝내지 못했습니다."
    except (ValueError, KeyError, IndexError, OSError, zipfile.BadZipFile):
        return (
            "Error: 새 파일 이름과 초안 내용을 확인해 주세요. 같은 이름의 파일은 덮어쓰지 않습니다."
        )
