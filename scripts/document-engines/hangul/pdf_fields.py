"""Resolve selectable PDF lines in unrotated page user space inside the isolated worker."""

import io
import json
import math
from pathlib import Path

import pypdfium2 as pdf
from pypdf import PdfReader, PdfWriter
from pypdf.annotations import Highlight
from pypdf.generic import ArrayObject, FloatObject


def fields(data):
    reader = PdfReader(io.BytesIO(data))
    if (
        reader.is_encrypted
        or "/AcroForm" in reader.root_object
        or len(reader.pages) > 50
    ):
        raise ValueError("Unsupported PDF")
    with pdf.PdfDocument(data) as document:
        items = []
        for page_number, page in enumerate(document):
            left, bottom, right, top = page.get_bbox()
            text = page.get_textpage()
            if text.count_chars() > 20000:
                raise ValueError("Page too large")
            boxes = []
            chars = []
            for i in range(text.count_chars() + 1):
                char = text.get_text_range(i, 1) if i < text.count_chars() else "\n"
                if char not in ("\n", "\r"):
                    chars.append(char)
                    if char.strip():
                        boxes.append(text.get_charbox(i))
                    continue
                value = "".join(chars).strip()
                if boxes and value and len(value) <= 1000:
                    x0, y0, x1, y1 = (
                        fn(col) for col, fn in zip(zip(*boxes), (min, min, max, max))
                    )
                    if (
                        left <= x0 < x1 <= right
                        and bottom <= y0 < y1 <= top
                        and y1 - y0 <= 72
                    ):
                        items.append(
                            {
                                "index": len(items),
                                "kind": "pdf",
                                "page": page_number + 1,
                                "value": value,
                                "rect": [x0, y0, x1, y1],
                            }
                        )
                        if len(items) > 500:
                            raise ValueError("Too many targets")
                chars = []
                boxes = []
    return items


def validate(before, after, selected):
    if not after.startswith(before) or fields(before) != fields(after):
        raise ValueError("Content changed")
    doc = PdfReader(io.BytesIO(after))
    original = PdfReader(io.BytesIO(before))
    if len(doc.pages) != len(original.pages):
        raise ValueError("Page count changed")
    for n, page in enumerate(doc.pages, 1):
        expected = [f for f in selected if f["page"] == n]
        old = len(original.pages[n - 1].annotations or [])
        annotations = page.annotations or []
        if len(annotations) != old + len(expected):
            raise ValueError("Annotation count changed")
        for item, field in zip(annotations[old:], expected, strict=True):
            annotation = item.get_object()
            if annotation["/Subtype"] != "/Highlight":
                raise ValueError("Unexpected annotation")
            for key, target in (("/Rect", field["rect"]), ("/QuadPoints", quad(field))):
                if not all(
                    math.isclose(float(x), y, abs_tol=0.001)
                    for x, y in zip(annotation[key], target, strict=True)
                ):
                    raise ValueError("Highlight moved")


def quad(field):
    x0, y0, x1, y1 = field["rect"]
    return [x0, y1, x1, y1, x0, y0, x1, y0]


def process(job, data):
    items = fields(data)
    if job["action"] == "extract":
        # A highlight list intentionally omits unpositioned text. Never use an
        # incomplete list as the full text export of a multi-page PDF.
        reader = PdfReader(io.BytesIO(data))

        def norm(text):
            return "".join(text.split())

        if not items:
            return b"[]"
        for page_number, page in enumerate(reader.pages, 1):
            extracted = "".join(
                field["value"] for field in items if field["page"] == page_number
            )
            if not norm(extracted) or norm(extracted) != norm(page.extract_text()):
                return b"[]"
        return json.dumps(items, ensure_ascii=False).encode()
    if job["action"] == "fields":
        return json.dumps(items, ensure_ascii=False).encode()
    if job["action"] != "edit":
        raise ValueError("Unsupported operation")
    selected = []
    writer = PdfWriter(io.BytesIO(data), incremental=True)
    for change in job["changes"]:
        field = items[change["index"]]
        if (
            change["before"] != field["value"]
            or change["after"] != "highlight"
            or field in selected
        ):
            raise ValueError("Invalid selection")
        selected.append(field)
        writer.add_annotation(
            page_number=field["page"] - 1,
            annotation=Highlight(
                rect=tuple(field["rect"]),
                quad_points=ArrayObject([FloatObject(v) for v in quad(field)]),
                highlight_color="FFE172",
            ),
        )
    writer.write("result.pdf")
    result = Path("result.pdf").read_bytes()
    validate(data, result, selected)
    return result
