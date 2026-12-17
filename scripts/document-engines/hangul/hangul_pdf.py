"""Render checked Hangul pages with a matching selectable text layer."""

import base64
import io
import json
import math
import re
import zipfile
from collections import Counter
from itertools import groupby
from pathlib import Path

import hangul_figures as figures
import pypdfium2 as pdf
import resvg_py
from lxml import etree
from PIL import Image, ImageChops, ImageStat
from reportlab.lib.utils import ImageReader
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import TTFont
from reportlab.pdfgen.canvas import Canvas

FONT = Path(__file__).parent / "fonts/NanumMyeongjo.ttf"
ALLOWED = {
    "svg",
    "defs",
    "clipPath",
    "rect",
    "line",
    "g",
    "text",
    "image",
    "circle",
    "path",
    "ellipse",
}


def normalized(text):
    return "".join(text.split())


def numbered_step(rect, row):
    """A step marker occupies the first cell of a one-row heading, before the caption."""
    draw = rect.find("{*}drawText")
    if draw is None or not re.fullmatch(r"[1-9][0-9]{0,2}", figures.text(draw)):
        return False
    cells = row.findall("{*}tc")
    size = rect.find("{*}curSz")
    return (
        len(cells) == 2
        and len(row.getparent().findall("{*}tr")) == 1
        and cells[0].find(".//{*}rect") is rect
        and figures.text(cells[0]) == figures.text(draw)
        and any(c.isalpha() for c in figures.text(cells[1]))
        and rect.find("{*}fillBrush/{*}winBrush") is not None
        and size is not None
        and size.get("width") == size.get("height")
        and int(size.get("width", "0")) > 0
    )


def check_inline_bars(rects, *, labeled_rows=False):
    scales = {}
    units = {}
    for rect in rects:
        row = next(rect.iterancestors("{*}tr"), None)
        pos = rect.find("{*}pos")
        if row is None:
            if rect.find("{*}drawText") is None or pos is None or pos.get("vertRelTo") != "PAPER":
                raise ValueError("Unsupported rectangle")
            continue
        if pos is None or pos.get("treatAsChar") != "1" or len(row.findall(".//{*}rect")) != 1:
            raise ValueError("Unsupported bar")
        if rect.find("{*}drawText") is not None:
            if not numbered_step(rect, row):
                raise ValueError("Unsupported step marker")
            continue
        labels = row.findall(".//{*}t")
        value = normalized(labels[-1].text or "") if labels else ""
        if labeled_rows and not value:
            prior = rect.getparent()
            while prior is not None and prior.getparent() is not row:
                prior = prior.getparent()
            cells = row.findall("{*}tc")
            if not cells or prior is not cells[-1]:
                raise ValueError("Missing bar column")
            values = [figures.text(cell) for cell in cells[1:-1]]
            candidates = [v for v in values if re.fullmatch(r"[0-9]+(?:\.[0-9]+)?%?", v)]
            if len(candidates) != 1:
                raise ValueError("Ambiguous bar value")
            value = candidates[0]
        label = re.fullmatch(
            r"([0-9]+(?:\.[0-9]+)?)(%|일|시간|분|초|개월|주|년|명|회|건|원|만원|억원|개|석)?", value
        )
        if label is None:
            raise ValueError("Missing bar value")
        number = float(label.group(1))
        unit = label.group(2)
        key = row.getparent()
        if units.setdefault(key, unit) != unit:
            raise ValueError("Inconsistent bar unit")
        width = int(rect.find("{*}curSz").get("width"))
        if (labeled_rows or unit) and number == 0 and 0 < width <= 113:
            continue
        if not math.isfinite(number) or number <= 0 or width <= 0:
            raise ValueError("Invalid bar")
        scales.setdefault(key, []).append((width, number))
    for bars in scales.values():
        width, number = max(bars)
        if any(abs(w - width * n / number) > 1.1 for w, n in bars):
            raise ValueError("Bar size mismatch")


def check_chart(root):
    groups = root.findall(".//{*}container")
    rects = root.findall(".//{*}rect")
    lines = root.findall(".//{*}line")
    if groups:
        if any(line.getparent() not in groups for line in lines):
            raise ValueError("Unsupported chart")
        inline = [r for r in rects if next(r.iterancestors("{*}container"), None) is None]
        for group in groups:
            figures.verify_bars(group, root, single=len(groups) == 1 and not inline)
        check_inline_bars(inline, labeled_rows=True)
    elif lines:
        raise ValueError("Unsupported chart")
    else:
        check_inline_bars(rects)


def compare_source(pages, pictures, geometry=None):
    with zipfile.ZipFile("source.hwpx") as archive:
        if sum(i.file_size for i in archive.infolist()) > 32 * 1024**2:
            raise ValueError("Large package")
        sections = [name for name in archive.namelist() if name.startswith("Contents/section")]
        if sections != ["Contents/section0.xml"]:
            raise ValueError("Unsupported section count")
        root = etree.fromstring(
            archive.read(sections[0]),
            etree.XMLParser(resolve_entities=False, no_network=True),
        )
        if any(
            root.find(".//{*}" + tag) is not None
            for tag in (
                "footer",
                "equation",
                "shape",
                "ole",
                "video",
                "chart",
                "arc",
                "curve",
                "connectLine",
                "formObject",
                "textart",
                "fieldBegin",
            )
        ):
            raise ValueError("Unsupported object")
        rich = (
            any(root.find(".//{*}" + tag) is not None for tag in ("polygon", "ellipse"))
            or root.find(".//{*}container") is not None
            or root.find(".//{*}tr//{*}rect/{*}drawText") is not None
        )
        if rich:
            if geometry is None:
                raise ValueError("Missing diagram evidence")
            figures.verify_geometry(root, geometry)
        elif geometry and any(k[0] in ("polygon", "ellipse") for k in geometry):
            raise ValueError("Unexpected diagram")
        figures.match_pictures(archive, root, pictures)
        check_chart(root)
        headers = root.findall(".//{*}header")
        if headers:
            if len(headers) != 1 or headers[0].get("applyPageType") != "BOTH":
                raise ValueError("Unsupported header")
            header = headers[0]
            title = normalized(
                "".join(str(part) for t in header.findall(".//{*}t") for part in t.itertext())
            )
            if not title or len(pages) < 2 or not all(p.startswith(title) for p in pages[1:]):
                raise ValueError("Missing repeated header")
            parent = header.getparent()
            if parent is None:
                raise ValueError("Missing header parent")
            parent.remove(header)
            pages = [pages[0], *(p[len(title) :] for p in pages[1:])]
            if rich and pages[0].startswith(title):
                pages[0] = pages[0][len(title) :]
        for table in root.findall(".//{*}tbl"):
            caption = table.find("{*}caption")
            if caption is not None:
                table.append(caption)
        source = normalized(
            "".join("".join(str(part) for part in t.itertext()) for t in root.findall(".//{*}t"))
        )
        if root.find(".//{*}pageNum") is not None:
            start = 1 if pages[0].endswith("-1-") else 0
            pages = [page.removesuffix(f"-{i}-") for i, page in enumerate(pages, start)]
        if rich:
            figures.match_pages(root, pages)
        elif not source or "".join(pages) != source:
            # A BOTH header can also render on page one when there is no cover.
            # Remove exactly one leading header and require the entire body to match.
            if not (
                headers
                and source
                and pages[0].startswith(title)
                and pages[0][len(title) :] + "".join(pages[1:]) == source
            ):
                raise ValueError("Lost text")


def render(index, font, pictures, fallback=None, geometry=None):
    root = etree.fromstring(
        Path(f"{index}.svg").read_bytes(),
        etree.XMLParser(resolve_entities=False, no_network=True),
    )
    width, height = (float(root.attrib[key]) for key in ("width", "height"))
    if not (100 <= width <= 1800 and 100 <= height <= 1800):
        raise ValueError("Unsupported paper")
    if geometry is not None:
        geometry.update(figures.rendered_geometry(root, width, height))
    visible = []
    fonts = [FONT]
    if fallback is not None:
        fonts.append(FONT.with_name("DejaVuSans.ttf"))
    for node in root.iter():
        kind = etree.QName(node).localname
        if kind not in ALLOWED:
            raise ValueError("Unsupported geometry")
        for attribute, raw in node.attrib.items():
            key, value = str(attribute), str(raw)
            if key == "href" and kind == "image":
                if not value.startswith(("data:image/png;base64,", "data:image/jpeg;base64,")):
                    raise ValueError("External picture")
                image = base64.b64decode(value.split(",", 1)[1], validate=True)
                pictures.append(image)
                with Image.open(io.BytesIO(image), formats=["PNG", "JPEG"]) as picture:
                    if picture.width * picture.height > 12_000_000:
                        raise ValueError("Oversize image")
                    picture.load()
            elif kind == "text" and key == "transform":
                match = re.fullmatch(
                    r"translate\(([0-9.]+),([0-9.]+)\) scale\(([0-9.]+),1\)", value
                )
                if not match:
                    raise ValueError("Unsupported text transform")
                left, top, ratio = map(float, match.groups())
                if not (0 <= left < width and 0 <= top < height and 0.75 <= ratio <= 1.25):
                    raise ValueError("Unsupported text scale")
            elif (
                key.endswith("href")
                or key in ("style", "opacity", "display", "visibility", "transform")
                or ("url(" in value.lower() and not re.fullmatch(r"url\(#[\w-]+\)", value))
            ):
                raise ValueError("Unsupported SVG attribute")
        if kind == "circle":
            if not 0 < float(node.get("r", "0")) <= 3:
                raise ValueError("Unsupported marker")
            visible.append("·")
        if kind == "text":
            primary = node.get("font-family", "").split(",")[0].strip(" '\"").casefold()
            if primary in {
                "pretendard",
                "pretendard variable",
                "nanumgothic",
                "나눔고딕",
            }:
                node.set("font-family", "NanumGothic")
                if FONT.with_name("NanumGothic.ttf") not in fonts:
                    fonts.extend(
                        [
                            FONT.with_name("NanumGothic.ttf"),
                            FONT.with_name("NanumGothicBold.ttf"),
                        ]
                    )
            else:
                node.set("font-family", font.face.familyName.decode("utf8"))
            visible.append(node.text or "")
        if kind == "image":
            x, y, w, h = (float(node.attrib[k]) for k in ("x", "y", "width", "height"))
            if not (x >= 0 and y >= 0 and 0 < w <= width - x and 0 < h <= height - y):
                raise ValueError("Image clipped")
    runs = json.loads(Path(f"{index}.json").read_bytes())["runs"]
    expected = normalized("".join(r["text"] for r in runs))
    if (
        not expected
        or expected != normalized("".join(visible))
        or any(
            not (
                font.face.charToGlyph.get(ord(ch))
                or (fallback and fallback.face.charToGlyph.get(ord(ch)))
            )
            for ch in expected
        )
    ):
        raise ValueError("Unsupported glyph or layout")
    png = resvg_py.svg_to_bytes(
        svg_string=etree.tostring(root, encoding="unicode"),
        font_files=[str(face) for face in fonts],
        font_family=font.face.familyName.decode("utf8"),
        skip_system_fonts=True,
        zoom=1.5,
        background="white",
    )
    with Image.open(io.BytesIO(png)) as page:
        if not any(page.convert("L").histogram()[:236]):
            raise ValueError("Empty page")
    Path(f"{index}.png").write_bytes(png)
    return width, height, runs, expected


def text_spans(value, font, fallback):
    def family(ch):
        if font.face.charToGlyph.get(ord(ch)):
            return "Nanum"
        if fallback and fallback.face.charToGlyph.get(ord(ch)):
            return "Symbols"
        raise ValueError("Unsupported mixed text")

    return [(face, "".join(group)) for face, group in groupby(value, family)]


def make_pdf():
    font = TTFont("Nanum", str(FONT))
    pdfmetrics.registerFont(font)
    fallback = None
    symbols = FONT.with_name("DejaVuSans.ttf")
    if symbols.is_file():
        fallback = TTFont("Symbols", str(symbols))
        pdfmetrics.registerFont(fallback)
    out = io.BytesIO()
    canvas = Canvas(out, invariant=1)
    texts = []
    pictures = []
    geometry = Counter()
    for index in range(len(list(Path.cwd().glob("*.svg")))):
        width, height, runs, expected = render(index, font, pictures, fallback, geometry)
        texts.append(expected)
        picture = ImageReader(f"{index}.png")
        w_pt, h_pt = (v / 2 for v in picture.getSize())
        if abs(w_pt - width * 0.75) > 0.5 or abs(h_pt - height * 0.75) > 0.5:
            raise ValueError("Paper size changed")
        canvas.setPageSize((w_pt, h_pt))
        canvas.drawImage(picture, 0, 0, w_pt, h_pt)
        for run in runs:
            value = re.sub(r"\s", " ", run["text"])
            if not value.strip():
                continue
            x, y, w, h, size = (run[k] for k in ("x", "y", "w", "h", "fontSize"))
            if not (
                0 <= x < width
                and 0 <= y < height
                and 0 < w <= width - x + 1
                and 0 < h <= height - y + 1
                and 1 <= size <= 300
            ):
                raise ValueError("Text outside page")
            layer = canvas.beginText(x * 0.75, h_pt - (y + h * 0.85) * 0.75)
            spans = text_spans(value, font, fallback)
            scale = w * 100 / sum(pdfmetrics.stringWidth(part, face, size) for face, part in spans)
            if not math.isfinite(scale) or not 35 <= scale <= 250:
                raise ValueError("Unexpected text metrics")
            layer.setHorizScale(scale)
            layer.setTextRenderMode(3)
            for face, part in spans:
                layer.setFont(face, size * 0.75)
                layer.textOut(part)
            canvas.drawText(layer)
        canvas.showPage()
    compare_source(texts, pictures, geometry)
    canvas.save()
    data = out.getvalue()
    if not texts or len(data) > 20 * 1024**2:
        raise ValueError("Invalid PDF")
    doc = pdf.PdfDocument(data)
    if len(doc) != len(texts):
        raise ValueError("Missing page")
    for index, expected in enumerate(texts):
        page = doc[index]
        if normalized(page.get_textpage().get_text_bounded()) != expected:
            raise ValueError("Text changed")
        pixels = page.render(scale=2).to_pil().convert("RGB")
        with Image.open(f"{index}.png") as png:
            if any(abs(a - b) > 1 for a, b in zip(pixels.size, png.size, strict=True)):
                raise ValueError("Paper size changed")
            delta = ImageChops.difference(png.convert("RGB"), pixels)
            if max(ImageStat.Stat(delta).mean) > 1:
                raise ValueError("Page rendering changed")
    return data
