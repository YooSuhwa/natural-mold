"""Convert simple Word reports to a checked Hangul working copy."""

import asyncio
import base64
import html
import io
import zipfile
from xml.etree.ElementTree import Element

from defusedxml import ElementTree
from fastapi import HTTPException
from PIL import Image

from app.services.artifacts import document_engine, hangul, office_checks, report_layout
from app.services.artifacts.report_layout import text

_WORD = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"


def picture(node: Element, parts: dict[str, bytes]) -> tuple[str, bytes]:
    extent = node.find("{*}inline/{*}extent")
    if extent is None or node.find(".//{*}srcRect") is not None:
        raise ValueError("Unsupported drawing")
    if any(x.attrib for x in node.findall(".//{*}xfrm")):
        raise ValueError("Unsupported picture transform")
    data = report_layout.word_image(node, parts)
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


def fragment(data: bytes) -> tuple[bytes, Element, list[bytes]]:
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
        or len(root.findall(".//{*}tbl")) > report_layout.MAX_TABLES
        or len(root.findall(".//{*}drawing")) > report_layout.MAX_IMAGES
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
    images = []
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
                images.append(image)
            else:
                content = html.escape(text(node))
            blocks.append(f"<p>{content}</p>")
        else:
            raise ValueError("Unsupported block")
    if len(root.findall(".//{*}drawing")) != len(images) or sum(map(len, images)) > 8 * 1024**2:
        raise ValueError("Missing picture")
    return "".join(blocks).encode(), root, images


def verify(source: Element, images: list[bytes] | None, result: bytes) -> None:
    actual, parts = hangul.section(result)
    if (
        text(source) != text(actual)
        or report_layout.blocks(source) != report_layout.blocks(actual)
        or report_layout.hangul_images(actual, parts) != (images or [])
    ):
        raise ValueError("Content changed")
    for block in actual.findall("{*}p"):
        picture_node = block.find("{*}run/{*}pic")
        if picture_node is not None:
            height = report_layout.dimensions(picture_node)[1]
            line = report_layout.single(report_layout.single(block, "linesegarray"), "lineseg")
            if int(line.attrib["vertsize"]) < height or int(line.attrib["textheight"]) < height:
                raise ValueError("Insufficient picture line height")
    for pic, extent in zip(
        actual.findall(".//{*}pic"), source.findall(".//{*}inline/{*}extent"), strict=True
    ):
        width, height = report_layout.dimensions(pic)
        x, y = (int(extent.attrib[key]) / 9525 for key in ("cx", "cy"))
        scale = min(1, 550 / x, 720 / y)
        if (width, height) != (75 * round(x * scale), 75 * round(y * scale)):
            raise ValueError("Incorrect picture dimensions")


async def import_hangul(data: bytes) -> bytes:
    try:
        html_data, source, images = await asyncio.to_thread(fragment, data)
        if await document_engine.run("check", "docx", "docx", data) != data:
            raise ValueError("Failed Word check")
        result = await document_engine.run("convert", "docx", "hwpx", html_data)
        await asyncio.to_thread(verify, source, images, result)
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
