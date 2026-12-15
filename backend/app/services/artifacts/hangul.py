"""Round-trip guarded HWPX generation and form filling."""

import asyncio
import io
import json
import zipfile
from typing import Annotated
from xml.etree.ElementTree import Element, tostring

from defusedxml import ElementTree
from fastapi import HTTPException
from pydantic import Field, model_validator
from sqlalchemy.ext.asyncio import AsyncSession

from app.authz.org_context import OrgContext
from app.services.artifacts import (
    document_engine,
    document_output,
    document_properties,
    hangul_tables,
    hangul_text,
)
from app.services.artifacts.hangul_text import content as content
from app.services.document_jobs import DOCUMENT_MIMES, document_mime

SECTION = "Contents/section0.xml"
Cell = Annotated[str, Field(max_length=45, pattern=r"^[^\x00-\x1f]*$")]


class HangulRequest(document_output.OutputRequest):
    title: str = Field(
        min_length=1, max_length=48, pattern=r"^[가-힣a-zA-Z0-9][가-힣a-zA-Z0-9 _()-]*$"
    )
    paragraphs: list[
        Annotated[str, Field(min_length=1, max_length=400, pattern=r"^[^\x00-\x1f]+$")]
    ] = Field(min_length=1, max_length=15)
    headers: list[Cell] = Field(default_factory=list, max_length=6)
    rows: list[Annotated[list[Cell], Field(max_length=6)]] = Field(
        default_factory=list, max_length=50
    )

    @model_validator(mode="after")
    def rectangle(self):
        if (
            bool(self.headers) != bool(self.rows)
            or any(len(r) != len(self.headers) for r in self.rows)
            or any(not h for h in self.headers)
        ):
            raise ValueError("표의 열 수를 확인해 주세요.")
        return self


def section(data: bytes) -> tuple[Element, dict[str, bytes]]:
    document_mime("result.hwpx", DOCUMENT_MIMES["hwpx"], data)
    try:
        with zipfile.ZipFile(io.BytesIO(data)) as z:
            if sum(i.file_size for i in z.infolist()) > 32 * 1024**2 or any(
                n.lower().startswith(("scripts/", "basic/")) for n in z.namelist()
            ):
                raise ValueError("Unsupported HWPX")
            parts = {name: z.read(name) for name in z.namelist() if not name.startswith("Preview/")}
        return ElementTree.fromstring(parts.pop(SECTION)), parts
    except (zipfile.BadZipFile, KeyError, ElementTree.ParseError, RuntimeError, OSError) as exc:
        raise ValueError("Invalid HWPX") from exc


def plain_text(node: Element) -> bool:
    return all(c.tag.endswith(("}nbSpace", "}fwSpace")) for c in node)


def fields(data: bytes, pages: list[dict] | None = None) -> list[dict]:
    root, parts = section(data)
    locations = hangul_tables.locations(root, pages) if pages else {}
    header = parts.get("Contents/header.xml")
    lookup = hangul_tables.styles(header) if locations and header else {}
    alignments = []
    if root.find(".//{*}tbl//{*}tbl") is not None:
        raise ValueError("Nested table")
    items = []
    paragraphs = []
    index = 0
    for table, tbl in enumerate(root.findall(".//{*}tbl"), 1):
        position = {}
        if table in locations:
            position["page"] = locations[table]
            row = tbl.find("{*}tr")
            headings = row.findall(".//{*}t")[:3] if row is not None else []
            option = hangul_tables.alignment(tbl, lookup)
            if option and all(plain_text(t) for t in headings):
                label = " · ".join(content(t) for t in headings)
                alignments.append(
                    {
                        "kind": "alignment",
                        "table": table,
                        "label": label[:72],
                        "value": option[0],
                        "options": option[1],
                        **position,
                    }
                )
        for tc in tbl.findall(".//{*}tc"):
            addr = tc.find("{*}cellAddr")
            slots = tc.findall(".//{*}t")
            if addr is not None and len(slots) == 1 and plain_text(slots[0]):
                row = int(addr.attrib["rowAddr"]) + 1
                column = int(addr.attrib["colAddr"]) + 1
                items.append(
                    {
                        "index": index,
                        "kind": "cell",
                        "table": table,
                        "row": row,
                        "column": column,
                        "value": content(slots[0]),
                        **position,
                    }
                )
            elif addr is not None and len(slots) > 1 and position:
                nodes = tc.findall("{*}subList/{*}p")
                for offset, node in enumerate(nodes):
                    text = node.find("{*}run/{*}t")
                    if len(nodes) < 2 or len(node) != 1 or len(node[0]) != 1:
                        continue
                    if text is None or not plain_text(text):
                        continue
                    value = content(text)
                    if not value.strip() or len(value) > 45:
                        continue
                    paragraphs.append(
                        {
                            "kind": "cell",
                            "cell_index": index,
                            "cell_paragraph": offset,
                            "table": table,
                            "row": int(addr.attrib["rowAddr"]) + 1,
                            "column": int(addr.attrib["colAddr"]) + 1,
                            "value": value,
                            **position,
                        }
                    )
            index += 1
    controls = [{**field, "index": index + i} for i, field in enumerate(alignments)]
    captions = hangul_text.caption_fields(root, pages, index + len(controls)) if pages else []
    prose = (
        hangul_text.report_fields(root, pages, index + len(controls))
        if pages and locations == {1: 2, 2: 3}
        else []
    )
    if not prose:
        prose = captions
    start = index + len(controls) + len(prose)
    extras = [{**f, "index": start + i} for i, f in enumerate(paragraphs)]
    body = hangul_text.body_fields(root, pages, start + len(extras)) if pages and locations else []
    return controls + prose + body + items + extras


def require_plain_grid(data: bytes, number: int, fields: list[dict]) -> None:
    root, _ = section(data)
    tbl = root.findall(".//{*}tbl")[number - 1]
    rows = int(tbl.attrib["rowCnt"])
    columns = int(tbl.attrib["colCnt"])
    cells = tbl.findall("{*}tr/{*}tc")
    matched = [f for f in fields if f["kind"] == "cell" and f["table"] == number]
    if rows * columns != len(cells) or len(matched) != len(cells):
        raise ValueError("Incomplete table")
    for i, c in enumerate(cells):
        span = c.find("{*}cellSpan")
        if (
            span is None
            or span.get("rowSpan") != "1"
            or span.get("colSpan") != "1"
            or (matched[i]["row"] - 1, matched[i]["column"] - 1) != divmod(i, columns)
            or c.find(".//{*}pic") is not None
            or c.find(".//{*}ctrl") is not None
            or len(c.findall(".//{*}p")) != 1
            or len(c.findall(".//{*}run")) != 1
        ):
            raise ValueError("Unsupported table cell")


async def targets(data: bytes) -> list[dict]:
    basic = await asyncio.to_thread(fields, data)
    if not basic:
        return basic
    try:
        geometry = await document_engine.run("fields", "hwpx", "hwpx", data)
    except HTTPException as e:
        if e.detail == "DOCUMENT_ENGINE_FAILED":
            return basic
        raise
    return await asyncio.to_thread(fields, data, json.loads(geometry))


def with_styles(data: bytes, changes: list[dict]) -> list[dict]:
    if not any(c.get("kind") == "alignment" for c in changes):
        return changes
    root, parts = section(data)
    return [
        {**c, "styles": hangul_tables.patch(root, parts["Contents/header.xml"], c)}
        if c.get("kind") == "alignment"
        else c
        for c in changes
    ]


def check_edit(before: bytes, after: bytes, changes: list[dict]) -> None:
    root, unchanged = section(before)
    actual, remaining = section(after)
    cells = root.findall(".//{*}tc")
    for edit in changes:
        if edit.get("kind") == "alignment":
            hangul_tables.patch(root, unchanged["Contents/header.xml"], edit)
            continue
        if edit.get("kind") == "paragraph":
            paragraph = root.findall("{*}p")[edit["paragraph"]]
            if "run_index" in edit:
                hangul_text.replace_run(paragraph, edit)
                continue
            text = paragraph.findall("{*}run/{*}t")
        else:
            if "cell_paragraph" in edit:
                cell = cells[edit["cell_index"]]
                p = cell.findall("{*}subList/{*}p")[edit["cell_paragraph"]]
                text = p.findall("{*}run/{*}t")
            else:
                text = cells[edit["index"]].findall(".//{*}t")
        if len(text) != 1 or content(text[0]) != edit["before"]:
            raise ValueError("Cell changed")
        text[0][:] = []
        text[0].text = edit["after"]
    if remaining != unchanged or tostring(root) != tostring(actual):
        raise ValueError("Out of scope change")


def check_new(body: HangulRequest, data: bytes) -> None:
    root, _ = section(data)
    words = [content(t) for t in root.findall(".//{*}t")]
    cells = ["".join(content(t) for t in c.findall(".//{*}t")) for c in root.findall(".//{*}tc")]
    expected = [body.title, *body.paragraphs, *body.headers, *(x for r in body.rows for x in r)]
    if [v for v in words if v] != [v for v in expected if v] or cells != expected[
        1 + len(body.paragraphs) :
    ]:
        raise ValueError("HWPX content mismatch")


def finalize(body: HangulRequest, data: bytes) -> bytes:
    _, parts = section(data)
    result = document_properties.hangul(data, parts.get("version.xml", b""))
    check_new(body, result)
    return result


async def build_document(body: HangulRequest) -> bytes:
    blocks: list = [["para", text] for text in [body.title, *body.paragraphs]]
    if body.headers:
        blocks.append(
            {
                "type": "table",
                "merge_labels": False,
                "header": body.headers,
                "rows": body.rows,
                "cols": [150 // len(body.headers)] * len(body.headers),
            }
        )
    spec = json.dumps(
        {"preset": "plain", "page_number": False, "blocks": blocks}, ensure_ascii=False
    )
    data = await document_engine.run("create", "json", "hwpx", spec.encode())
    try:
        data = await asyncio.to_thread(finalize, body, data)
    except ValueError:
        raise HTTPException(422, "DOCUMENT_VALIDATION_FAILED") from None
    return data


async def generate(db: AsyncSession, context: OrgContext, body: HangulRequest):
    return await document_output.publish(
        db,
        context,
        body,
        operation="hangul_generation",
        name=body.title + ".hwpx",
        mime=DOCUMENT_MIMES["hwpx"],
        build=lambda: build_document(body),
        generation_target="hwpx",
        metadata={"engine": document_engine.image("hwpx"), "spec_revision": 1},
    )
