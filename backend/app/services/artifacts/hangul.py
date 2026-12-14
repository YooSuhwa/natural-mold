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
from app.services.artifacts import document_engine, document_output, document_properties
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


def content(node: Element) -> str:
    text = node.text or ""
    for child in node:
        if not child.tag.endswith(("}nbSpace", "}fwSpace")):
            raise ValueError("Unsupported markup")
        text += " " + (child.tail or "")
    return text


def fields(data: bytes) -> list[dict]:
    root, _ = section(data)
    if root.find(".//{*}tbl//{*}tbl") is not None:
        raise ValueError("Nested table")
    items = []
    index = 0
    for table, tbl in enumerate(root.findall(".//{*}tbl"), 1):
        for tc in tbl.findall(".//{*}tc"):
            addr = tc.find("{*}cellAddr")
            slots = tc.findall(".//{*}t")
            if addr is not None and len(slots) == 1 and not len(slots[0]):
                row = int(addr.attrib["rowAddr"]) + 1
                column = int(addr.attrib["colAddr"]) + 1
                items.append(
                    {
                        "index": index,
                        "kind": "cell",
                        "table": table,
                        "row": row,
                        "column": column,
                        "value": slots[0].text or "",
                    }
                )
            index += 1
    return items


def check_edit(before: bytes, after: bytes, changes: list[dict]) -> None:
    root, unchanged = section(before)
    actual, remaining = section(after)
    cells = root.findall(".//{*}tc")
    for edit in changes:
        text = cells[edit["index"]].findall(".//{*}t")
        if len(text) != 1 or len(text[0]) or (text[0].text or "") != edit["before"]:
            raise ValueError("Cell changed")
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
