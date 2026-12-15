"""Prepare only the conversion copy of a single-section Word report."""

import io
import re
from zipfile import ZIP_DEFLATED, ZipFile

from app.services.artifacts import office_checks, word_hangul

WORD = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"
DRAWING = re.compile(rb"<w:drawing[ >].*?</w:drawing>", re.S)
EXTENT = re.compile(rb'<(?:wp:extent|a:ext) cx="(\d+)" cy="(\d+)"\s*/>')


def fit(data: bytes) -> bytes:
    _, root, images = word_hangul.fragment(data)
    if not images:
        return data
    sizes = root.findall(".//" + WORD + "pgSz")
    margins = root.findall(".//" + WORD + "pgMar")
    if len(sizes) != 1 or len(margins) != 1 or len(root.findall(".//" + WORD + "sectPr")) != 1:
        raise ValueError("Cannot determine printable area")
    limits = []
    for axis, edges in (("w", ("left", "right")), ("h", ("top", "bottom"))):
        page = int(sizes[0].attrib[WORD + axis])
        pads = [int(margins[0].attrib[WORD + side]) for side in edges]
        if not 0 < page <= 31680 or min(pads) < 0 or sum(pads) >= page:
            raise ValueError("Invalid print margins")
        limits.append((page - sum(pads)) * 635)
    parts = office_checks.check_office(data, "docx")
    name = "word/document.xml"

    def scale(match: re.Match[bytes]):
        drawing = match.group()
        pairs = EXTENT.findall(drawing)
        if len(pairs) != 2 or pairs[0] != pairs[1]:
            raise ValueError("Unsupported picture size")
        x, y = map(int, pairs[0])
        factor = min(1, limits[0] / x, limits[1] / y)
        if factor == 1:
            return drawing
        new_x, new_y = int(x * factor), int(y * factor)
        if min(new_x, new_y) < 9525:
            raise ValueError("Invalid picture ratio")
        return EXTENT.sub(
            lambda part: (
                part.group()
                .replace(b'cx="' + pairs[0][0] + b'"', f'cx="{new_x}"'.encode())
                .replace(b'cy="' + pairs[0][1] + b'"', f'cy="{new_y}"'.encode())
            ),
            drawing,
        )

    xml, n = DRAWING.subn(scale, parts[name])
    if n != len(images):
        raise ValueError("Ambiguous drawing count")
    if xml == parts[name]:
        return data
    parts[name] = xml
    out = io.BytesIO()
    with ZipFile(out, "w", ZIP_DEFLATED) as archive:
        for key, raw in parts.items():
            archive.writestr(key, raw)
    return out.getvalue()
