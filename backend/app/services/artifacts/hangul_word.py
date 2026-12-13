"""Import a single-section, text-only Hangul form into a separate Word file."""

import asyncio
from xml.etree.ElementTree import Element

from defusedxml import ElementTree
from fastapi import HTTPException

from app.services.artifacts import document_engine, hangul, office_checks

_ALLOWED = frozenset(
    [
        "autoNumFormat",
        "cellAddr",
        "cellMargin",
        "cellSpan",
        "cellSz",
        "colPr",
        "ctrl",
        "endNotePr",
        "footNotePr",
        "grid",
        "inMargin",
        "lineNumberShape",
        "linesegarray",
        "lineseg",
        "margin",
        "nbSpace",
        "fwSpace",
        "noteLine",
        "noteSpacing",
        "numbering",
        "offset",
        "outMargin",
        "p",
        "pageBorderFill",
        "pagePr",
        "placement",
        "pos",
        "run",
        "sec",
        "secPr",
        "startNum",
        "subList",
        "sz",
        "t",
        "tbl",
        "tc",
        "tr",
        "visibility",
    ]
)


def form(data: bytes) -> Element:
    root, parts = hangul.section(data)
    if (
        any(name.lower().startswith(("bindata/", "contents/section")) for name in parts)
        or any(node.tag.rsplit("}", 1)[-1] not in _ALLOWED for node in root.iter())
        or any(node.get("pageBreak") == "1" for node in root.iter())
        or any(
            span.get("rowSpan") != "1" or span.get("colSpan") != "1"
            for span in root.findall(".//{*}cellSpan")
        )
        or len(root.findall(".//{*}tbl")) > 1
    ):
        raise ValueError("Unsupported form")
    return root


def compare(root: Element, data: bytes) -> None:
    parts = office_checks.check_office(data, "docx")
    word = ElementTree.fromstring(parts["word/document.xml"])

    def text(node: Element) -> str:
        return "".join(hangul.content(t) for t in node.findall(".//{*}t")).replace("\xa0", " ")

    def tables(node: Element):
        return [
            [[text(cell) for cell in row.findall("./{*}tc")] for row in table.findall("./{*}tr")]
            for table in node.findall(".//{*}tbl")
        ]

    if (
        not text(root).strip()
        or text(root) != text(word)
        or tables(root) != tables(word)
        or any(word.findall(".//{*}" + tag) for tag in ("drawing", "vMerge", "gridSpan"))
    ):
        raise ValueError("Converted content changed")


async def import_word(data: bytes) -> bytes:
    if len(data) > 4 * 1024**2:
        raise HTTPException(413, "DOCUMENT_TOO_LARGE")
    try:
        source = await asyncio.to_thread(form, data)
        result = await document_engine.run("convert", "hwpx", "docx", data)
        await asyncio.to_thread(compare, source, result)
        return result
    except (ValueError, ElementTree.ParseError) as exc:
        raise HTTPException(422, "CONVERSION_LOSS") from exc
