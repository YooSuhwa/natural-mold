"""Render checked Hangul pages with a matching selectable text layer."""

import base64
import io
import json
import math
import re
import zipfile
from pathlib import Path

import pypdfium2 as pdf
import resvg_py
from lxml import etree
from PIL import Image, ImageChops, ImageStat
from reportlab.lib.utils import ImageReader
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import TTFont
from reportlab.pdfgen.canvas import Canvas

FONT = Path(__file__).parent / "fonts/NanumMyeongjo.ttf"
ALLOWED = {"svg", "defs", "clipPath", "rect", "line", "g", "text", "image", "circle"}


def normalized(text):
    return "".join(text.split())


def check_chart(root):
    groups = root.findall(".//{*}container")
    rects = root.findall(".//{*}rect")
    lines = root.findall(".//{*}line")
    if not (groups or rects or lines):
        return
    if (
        len(groups) != 1
        or len(lines) != 1
        or lines != groups[0].findall("{*}line")
        or rects != groups[0].findall("{*}rect")
        or len(rects) % 3
        or not 6 <= len(rects) <= 24
    ):
        raise ValueError("Unsupported chart")

    def value(node):
        return normalized("".join("".join(t.itertext()) for t in node.findall(".//{*}t")))

    count = len(rects) // 3
    data = root.find(".//{*}tbl").findall("{*}tr")[1 : count + 1]
    labels = [value(r) for r in rects[2 * count :]]
    series = [value(r) for r in rects[count : 2 * count]]
    if (
        [value(r[0]) for r in data] != labels
        or [value(r[1]) for r in data] != series
        or not all(re.fullmatch(r"[0-9][0-9,]*", s) for s in series)
    ):
        raise ValueError("Stale chart")
    numbers = [int(s.replace(",", "")) for s in series]
    if min(numbers) <= 0:
        raise ValueError("Cannot verify empty columns")
    heights = [int(box.find("{*}curSz").get("height")) for box in rects[:count]]
    scale = max(heights) / max(numbers)
    if min(heights) <= 0 or any(
        abs(h - n * scale) > 1.1 for h, n in zip(heights, numbers, strict=True)
    ):
        raise ValueError("Chart size mismatch")


def compare_source(pages, pictures):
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
                "header",
                "footer",
                "equation",
                "shape",
                "ole",
                "video",
                "chart",
                "ellipse",
                "polygon",
                "arc",
                "curve",
                "connectLine",
                "formObject",
                "textart",
                "fieldBegin",
            )
        ):
            raise ValueError("Unsupported object")
        check_chart(root)
        source = normalized(
            "".join("".join(str(part) for part in t.itertext()) for t in root.findall(".//{*}t"))
        )
        if root.find(".//{*}pageNum") is not None:
            pages = [page.removesuffix(f"-{i}-") for i, page in enumerate(pages, 1)]
        if not source or "".join(pages) != source:
            raise ValueError("Lost text")
        blobs = [
            archive.read(n)
            for n in archive.namelist()
            if n.startswith("BinData/") and not n.endswith("/")
        ]
        if len(root.findall(".//{*}pic")) != len(pictures) or sorted(blobs) != sorted(pictures):
            raise ValueError("Lost image")


def render(index, font, pictures):
    root = etree.fromstring(
        Path(f"{index}.svg").read_bytes(),
        etree.XMLParser(resolve_entities=False, no_network=True),
    )
    width, height = (float(root.attrib[key]) for key in ("width", "height"))
    if not (100 <= width <= 1800 and 100 <= height <= 1800):
        raise ValueError("Unsupported paper")
    visible = []
    fonts = [FONT]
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
            if primary in {"pretendard", "pretendard variable", "nanumgothic", "나눔고딕"}:
                node.set("font-family", "NanumGothic")
                if len(fonts) == 1:
                    fonts.extend(
                        [FONT.with_name("NanumGothic.ttf"), FONT.with_name("NanumGothicBold.ttf")]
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
        or any(not font.face.charToGlyph.get(ord(ch)) for ch in expected)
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


def make_pdf():
    font = TTFont("Nanum", str(FONT))
    pdfmetrics.registerFont(font)
    out = io.BytesIO()
    canvas = Canvas(out, invariant=1)
    texts = []
    pictures = []
    for index in range(len(list(Path.cwd().glob("*.svg")))):
        width, height, runs, expected = render(index, font, pictures)
        texts.append(expected)
        picture = ImageReader(f"{index}.png")
        w_pt, h_pt = (v / 2 for v in picture.getSize())
        if abs(w_pt - width * 0.75) > 0.5 or abs(h_pt - height * 0.75) > 0.5:
            raise ValueError("Paper size changed")
        canvas.setPageSize((w_pt, h_pt))
        canvas.drawImage(picture, 0, 0, w_pt, h_pt)
        for run in runs:
            value = run["text"]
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
            layer.setFont("Nanum", size * 0.75)
            scale = w * 100 / pdfmetrics.stringWidth(value, "Nanum", size)
            if not math.isfinite(scale) or not 35 <= scale <= 250:
                raise ValueError("Unexpected text metrics")
            layer.setHorizScale(scale)
            layer.setTextRenderMode(3)
            layer.textOut(value)
            canvas.drawText(layer)
        canvas.showPage()
    compare_source(texts, pictures)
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
