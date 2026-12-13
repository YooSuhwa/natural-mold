"""Convert simple Word reports to a checked Hangul working copy."""

import asyncio
import base64
import html
import io
import re
import zipfile
from xml.etree.ElementTree import Element

from defusedxml import ElementTree
from fastapi import HTTPException
from PIL import Image

from app.services.artifacts import document_engine, hangul, office_checks

_REL = "{http://schemas.openxmlformats.org/officeDocument/2006/relationships}"
_WORD = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"


def text(node: Element) -> str:
    return "".join(hangul.content(t) for t in node.findall(".//{*}t")).replace("\xa0", " ")


def picture(node: Element, parts: dict[str, bytes]) -> tuple[str, bytes]:
    extent = node.find("{*}inline/{*}extent")
    blips = node.findall(".//{*}blip")
    if extent is None or len(blips) != 1 or node.find(".//{*}srcRect") is not None:
        raise ValueError("Unsupported drawing")
    rid = blips[0].attrib[_REL + "embed"]
    rels = ElementTree.fromstring(parts["word/_rels/document.xml.rels"])
    paths = [
        rel.attrib["Target"]
        for rel in rels
        if rel.get("Id") == rid and rel.attrib["Type"].endswith("/image")
    ]
    if len(paths) != 1 or not re.fullmatch(r"media/[\w.-]+\.(?:png|jpg|jpeg)", paths[0], re.I):
        raise ValueError("Invalid image relationship")
    data = parts["word/" + paths[0]]
    with Image.open(io.BytesIO(data), formats=["PNG", "JPEG"]) as image:
        if image.width * image.height > 12_000_000 or getattr(image, "is_animated", False):
            raise ValueError("Unsupported image")
        mime = Image.MIME[image.format or ""]
        image.verify()
    width, height = (int(extent.attrib[key]) / 9525 for key in ("cx", "cy"))
    if not 0 < min(width, height) <= max(width, height) <= 50000:
        raise ValueError("Invalid size")
    scale = min(1, 550 / width, 720 / height)
    w, h = round(width * scale), round(height * scale)
    if not min(w, h):
        raise ValueError("Invalid aspect ratio")
    encoded = base64.b64encode(data).decode()
    return f'<img width="{w}" height="{h}" src="data:{mime};base64,{encoded}"/>', data


def fragment(data: bytes) -> tuple[bytes, Element, bytes | None]:
    parts = office_checks.check_office(data, "docx")
    root = ElementTree.fromstring(parts["word/document.xml"])
    body = root.find(_WORD + "body")
    if (
        body is None
        or not text(body).strip()
        or any(
            n.startswith(("word/header", "word/footer", "word/comments", "word/embeddings/"))
            for n in parts
        )
        or len(root.findall(".//{*}tbl")) > 1
        or len(root.findall(".//{*}drawing")) > 1
        or any(
            root.find(".//{*}" + tag) is not None
            for tag in (
                "numPr",
                "vMerge",
                "gridSpan",
                "numId",
                "sectPrChange",
                "ins",
                "del",
                "vanish",
                "footnoteReference",
                "endnoteReference",
                "pageBreakBefore",
                "sym",
                "fldSimple",
                "br",
                "tab",
                "pict",
                "hyperlink",
                "object",
                "fldChar",
                "altChunk",
                "txbxContent",
            )
        )
    ):
        raise ValueError("Unsupported report")
    blocks = []
    image = None
    for node in body:
        if node.tag == _WORD + "sectPr":
            continue
        if node.tag == _WORD + "tbl":
            rows = node.findall(_WORD + "tr")
            columns = len(rows[0].findall(_WORD + "tc")) if rows else 0
            if not (1 <= columns <= 6 and len(rows) <= 50):
                raise ValueError("Unsupported table")
            blocks.append("<table>")
            for row in rows:
                cells = row.findall(_WORD + "tc")
                if len(cells) != columns or any(len(c.findall(_WORD + "p")) != 1 for c in cells):
                    raise ValueError("Unsupported cell")
                blocks.append(
                    "<tr>"
                    + "".join("<td>" + html.escape(text(c)) + "</td>" for c in cells)
                    + "</tr>"
                )
            blocks.append("</table>")
        elif node.tag == _WORD + "p":
            drawing = node.find(_WORD + "r/" + _WORD + "drawing")
            if drawing is not None:
                if text(node):
                    raise ValueError("Unsupported inline caption")
                content, image = picture(drawing, parts)
            else:
                content = html.escape(text(node))
            blocks.append(f"<p>{content}</p>")
        else:
            raise ValueError("Unsupported block")
    if bool(root.findall(".//{*}drawing")) != bool(image):
        raise ValueError("Missing picture")
    return "".join(blocks).encode(), root, image


def verify(source: Element, image: bytes | None, result: bytes) -> None:
    actual, parts = hangul.section(result)

    def tables(node: Element):
        return [
            [[text(c) for c in r.findall("{*}tc")] for r in t.findall("{*}tr")]
            for t in node.findall(".//{*}tbl")
        ]

    if (
        text(source) != text(actual)
        or tables(source) != tables(actual)
        or [v for k, v in parts.items() if k.startswith("BinData/")] != ([image] if image else [])
        or len(actual.findall(".//{*}pic")) != int(bool(image))
    ):
        raise ValueError("Content changed")
    if image:
        size = actual.find(".//{*}pic/{*}sz")
        extent = source.find(".//{*}inline/{*}extent")
        if size is None or extent is None:
            raise ValueError("Missing dimensions")
        w, h = (int(size.attrib[key]) / 75 for key in ("width", "height"))
        x, y = (int(extent.attrib[key]) for key in ("cx", "cy"))
        if not (0 < w <= 550 and 0 < h <= 720 and abs(w * y - h * x) <= max(x, y)):
            raise ValueError("Incorrect picture dimensions")


async def import_hangul(data: bytes) -> bytes:
    try:
        html_data, source, image = await asyncio.to_thread(fragment, data)
        if await document_engine.run("check", "docx", "docx", data) != data:
            raise ValueError("Failed Word check")
        result = await document_engine.run("convert", "docx", "hwpx", html_data)
        await asyncio.to_thread(verify, source, image, result)
        return result
    except (
        ValueError,
        IndexError,
        KeyError,
        OverflowError,
        ElementTree.ParseError,
        zipfile.BadZipFile,
        Image.DecompressionBombError,
        OSError,
        SyntaxError,
    ) as exc:
        raise HTTPException(422, "CONVERSION_LOSS") from exc
