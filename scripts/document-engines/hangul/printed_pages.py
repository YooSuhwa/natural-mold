"""Independently read, measure and rasterize the PDF returned by the print guest."""

import base64
import io
import json
import math
import re


def compact(text):
    return re.sub(r"[\s\x01]", "", text)


def inside(box, width, height):
    lft, bottom, right, top = box
    return -0.5 <= lft < right <= width + 0.5 and -0.5 <= bottom < top <= height + 0.5


_LIGATURES = str.maketrans({"ﬀ": "ff", "ﬁ": "fi", "ﬂ": "fl", "ﬃ": "ffi", "ﬄ": "ffl"})


def verified_text(rendered, extracted):
    value = compact(rendered).replace("\x02", "-").translate(_LIGATURES)
    if not value or value != compact(extracted).translate(_LIGATURES) or "\ufffd" in value:
        raise ValueError("Incomplete text")
    return value


def page_text(page, text, extracted):
    """Recover interleaved lines only when each visible glyph has one unique source box."""
    rendered = text.get_text_bounded()
    try:
        return verified_text(rendered, extracted)
    except ValueError:
        if text.count_chars() > 2048:
            raise
    glyphs = {}
    for obj in page.get_objects(filter=[1], textpage=text):
        glyph = compact(obj.extract())
        if not glyph:
            continue
        box = obj.get_bounds()
        if len(glyph) != 1 or box in glyphs or not all(map(math.isfinite, box)):
            raise ValueError("Ambiguous glyph")
        glyphs[box] = (len(glyphs), glyph)
    drawn = "".join(glyph for _, glyph in glyphs.values())
    seen = []
    visible = []
    for i in range(text.count_chars()):
        glyph = compact(text.get_text_range(i, 1))
        if not glyph:
            continue
        obj = text.get_textobj(i)
        if obj is None or (box := obj.get_bounds()) not in glyphs:
            raise ValueError("Missing glyph")
        position, expected = glyphs.pop(box)
        if glyph != expected or any(j > position and top > box[1] for j, top in seen):
            raise ValueError("Reordered glyphs on the same line")
        seen.append((position, box[3]))
        visible.append(glyph)
    if glyphs or "".join(visible) != compact(rendered):
        raise ValueError("Incomplete text")
    return verified_text(drawn, extracted)


def inspect(data, include_png):
    import pypdfium2 as pdf
    from PIL import ImageStat
    from pypdf import PdfReader

    reader = PdfReader(io.BytesIO(data))
    if reader.is_encrypted or any(
        key in reader.root_object for key in ("/AcroForm", "/OpenAction", "/AA", "/Names")
    ):
        raise ValueError("Interactive PDF")
    pages = []
    budget = 12 * 1024**2
    with pdf.PdfDocument(data) as doc:
        if not 1 <= len(doc) == len(reader.pages) <= 12:
            raise ValueError("Invalid page count")
        for i, page in enumerate(doc):
            width, height = page.get_size()
            if not 48 <= width <= 2048 or not 48 <= height <= 2048 or page.get_rotation():
                raise ValueError("Unexpected page geometry")
            src = reader.pages[i]
            if src.annotations or "/AA" in src:
                raise ValueError("Interactive page")
            text = page.get_textpage()
            count = text.count_chars()
            if count > 50000:
                raise ValueError("Too much text")
            value = page_text(page, text, src.extract_text())
            for j in range(count):
                if text.get_text_range(j, 1).strip() and not inside(
                    text.get_charbox(j), width, height
                ):
                    raise ValueError("Clipped text")
            images = []
            bars = []
            for obj in page.get_objects(filter=[2, 3]):
                box = obj.get_bounds()
                if not all(map(math.isfinite, box)):
                    raise ValueError("Invalid shape")
                if isinstance(obj, pdf.PdfImage):
                    if not inside(box, width, height):
                        raise ValueError("Clipped picture")
                    images.append(box)
                elif box[2] - box[0] > 3 and box[3] - box[1] > 1 and box[2] - box[0] < width * 0.85:
                    bars.append(box)
                if len(images) > 40 or len(bars) > 2048:
                    raise ValueError("Too many objects")
            image = page.render(scale=1).to_pil().convert("RGB")
            if max(ImageStat.Stat(image).stddev) < 1:
                raise ValueError("Blank output")
            record = {
                "text": value,
                "width": width,
                "height": height,
                "images": images,
                "shapes": bars,
            }
            if include_png:
                buf = io.BytesIO()
                image.save(buf, format="PNG")
                budget -= buf.tell()
                if budget < 0:
                    raise ValueError("Oversize preview")
                record["png"] = base64.b64encode(buf.getvalue()).decode("ascii")
            pages.append(record)
    return json.dumps(pages, ensure_ascii=False, allow_nan=False).encode()
