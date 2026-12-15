"""Import a single-section Hangul form into a separate Word file."""

import asyncio
from xml.etree.ElementTree import Element

from defusedxml import ElementTree
from fastapi import HTTPException
from PIL import Image

from app.services.artifacts import (
    document_engine,
    hangul,
    office_checks,
    report_layout,
    word_hangul,
)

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
        "pageNum",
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


_PICTURE_TAGS = frozenset(
    [
        "pic",
        "orgSz",
        "curSz",
        "flip",
        "rotationInfo",
        "renderingInfo",
        "transMatrix",
        "scaMatrix",
        "rotMatrix",
        "imgRect",
        "pt0",
        "pt1",
        "pt2",
        "pt3",
        "imgClip",
        "imgDim",
        "img",
        "effects",
        "shapeComment",
    ]
)


def page_number(root: Element) -> str | None:
    numbers = root.findall(".//{*}pageNum")
    if not numbers:
        return None
    if (
        len(numbers) != 1
        or numbers != root.findall("./{*}p/{*}run/{*}ctrl/{*}pageNum")
        or numbers[0].get("formatType") != "DIGIT"
        or numbers[0].get("pos") != "BOTTOM_CENTER"
        or numbers[0].get("sideChar", "") not in {"", "-"}
        or any(n.get("page", "0") not in {"0", "1"} for n in root.findall(".//{*}startNum"))
        or any(
            n.get("hideFirstPageNum", "0") != "0" or n.get("hideFirstFooter", "0") != "0"
            for n in root.findall(".//{*}visibility")
        )
    ):
        raise ValueError("Unsupported form page number")
    return numbers[0].get("sideChar", "")


def check_page_number(root: Element, word: Element, parts: dict[str, bytes]):
    side = page_number(root)
    if side is None:
        return
    ns = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"
    rel = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
    refs = word.findall(f"./{ns}body/{ns}sectPr/{ns}footerReference")
    if (
        len(refs) != 1
        or refs[0].get(ns + "type") != "default"
        or word.find(".//" + ns + "titlePg") is not None
        or any(
            n.get(ns + "start", "1") != "1" or n.get(ns + "fmt", "decimal") != "decimal"
            for n in word.findall(".//" + ns + "pgNumType")
        )
        or "word/_rels/document.xml.rels" not in parts
        or "word/footer1.xml" not in parts
    ):
        raise ValueError("Missing page number reference")
    rid = refs[0].get("{" + rel + "}id")
    links = ElementTree.fromstring(parts["word/_rels/document.xml.rels"])
    record = [n for n in links if n.get("Id") == rid or n.get("Type") == rel + "/footer"]
    if (
        not rid
        or len(record) != 1
        or record[0].get("Target") != "footer1.xml"
        or record[0].get("Type") != rel + "/footer"
        or record[0].get("Id") != rid
    ):
        raise ValueError("Broken page number reference")
    footer = ElementTree.fromstring(parts["word/footer1.xml"])
    align = footer.find(f"{ns}p/{ns}pPr/{ns}jc")
    seq = []
    for child in footer.iter():
        if child.tag == ns + "fldChar":
            seq.append(("field", child.get(ns + "fldCharType")))
        elif child.tag == ns + "instrText":
            seq.append(("code", (child.text or "").strip()))
        elif child.tag == ns + "t":
            seq.append(("text", child.text))
    expected = [
        ("field", "begin"),
        ("code", "PAGE"),
        ("field", "separate"),
        ("text", "1"),
        ("field", "end"),
    ]
    if side:
        expected = [("text", side + " "), *expected, ("text", " " + side)]
    if (
        footer.tag != ns + "ftr"
        or align is None
        or align.get(ns + "val") != "center"
        or seq != expected
    ):
        raise ValueError("Incorrect page number field")


def form(data: bytes) -> tuple[Element, list[bytes]]:
    root, parts = hangul.section(data)
    picture_nodes = {n for p in root.findall(".//{*}pic") for n in p.iter()}
    tables = root.findall(".//{*}tbl")
    if (
        any(name.lower().startswith("contents/section") for name in parts)
        or any(
            node.tag.rsplit("}", 1)[-1]
            not in (_ALLOWED | _PICTURE_TAGS if node in picture_nodes else _ALLOWED)
            for node in root.iter()
        )
        or any(node.get("pageBreak") == "1" for node in root.iter())
        or any(
            span.get("rowSpan") != "1" or span.get("colSpan") != "1"
            for span in root.findall(".//{*}cellSpan")
        )
        or len(tables) > report_layout.MAX_TABLES
        or any(not t.findall("{*}tr") for t in tables)
    ):
        raise ValueError("Unsupported form")
    page_number(root)
    if any(n.text not in (None, "그림입니다.") for n in root.findall(".//{*}shapeComment")):
        raise ValueError("Unsupported form picture description")
    try:
        report_layout.blocks(root)
        return root, report_layout.hangul_images(root, parts)
    except (ValueError, KeyError) as exc:
        raise ValueError("Unsupported form") from exc


def compare(root: Element, data: bytes, images: list[bytes] | None = None) -> None:
    parts = office_checks.check_office(data, "docx")
    word = ElementTree.fromstring(parts["word/document.xml"])
    if (
        not report_layout.text(root).strip()
        or report_layout.text(root) != report_layout.text(word)
        or report_layout.blocks(root) != report_layout.blocks(word)
        or any(word.findall(".//{*}" + tag) for tag in ("vMerge", "gridSpan"))
    ):
        raise ValueError("Converted content changed")
    check_page_number(root, word, parts)
    draws = word.findall(".//{*}drawing")
    expected = images or []
    if len(draws) != len(expected) or set(expected) != {
        v for k, v in parts.items() if k.startswith("word/media/") and v
    }:
        raise ValueError("Converted picture data changed")
    for pic, drawing, image in zip(root.findall(".//{*}pic"), draws, expected, strict=True):
        extent = drawing.find("{*}inline/{*}extent")
        if extent is None or word_hangul.picture(drawing, parts)[1] != image:
            raise ValueError("Converted picture changed")
        size = tuple(int(extent.attrib[key]) for key in ("cx", "cy"))
        if size != tuple(
            max(1, (value + 37) // 75) * 9525 for value in report_layout.dimensions(pic)
        ):
            raise ValueError("Converted picture dimensions changed")


async def import_word(data: bytes) -> bytes:
    if len(data) > 4 * 1024**2:
        raise HTTPException(413, "DOCUMENT_TOO_LARGE")
    try:
        source, images = await asyncio.to_thread(form, data)
        result = await document_engine.run("convert", "hwpx", "docx", data)
        await asyncio.to_thread(compare, source, result, images)
        return result
    except (
        ValueError,
        ElementTree.ParseError,
        KeyError,
        Image.DecompressionBombError,
        OSError,
        SyntaxError,
        OverflowError,
    ) as exc:
        raise HTTPException(422, "CONVERSION_LOSS") from exc
