"""Validate both the input and an independent reading of the rendered pages."""

import asyncio
import json
import re
from dataclasses import dataclass
from zipfile import BadZipFile

from defusedxml import ElementTree
from fastapi import HTTPException

from app.schemas.document_editing import MAX_EDIT_BYTES
from app.services.artifacts import (
    document_engine,
    office_checks,
    office_fields,
    print_charts,
    print_html,
    print_sheet,
    print_word,
    report_layout,
)
from app.services.artifacts.print_charts import compact

_INVALID_DOCUMENT = (
    ValueError,
    KeyError,
    TypeError,
    IndexError,
    OverflowError,
    ZeroDivisionError,
    BadZipFile,
    ElementTree.ParseError,
    OSError,
    SyntaxError,
)


@dataclass(frozen=True)
class PageContent:
    text: str
    images: int
    bars: print_charts.Bars | None = None
    chart_offset: int | None = None

    def check(self, pages: list[dict]):
        printed = "".join(p["text"] for p in pages)
        value = compact(self.text)
        offset = len(value) if self.chart_offset is None else self.chart_offset
        prefix, suffix = value[:offset], value[offset:]
        if (
            not value
            or not printed.startswith(prefix)
            or not printed.endswith(suffix)
            or len(printed) < len(value)
            or self.images != sum(len(p["images"]) for p in pages)
        ):
            raise ValueError("Printed text or picture count changed")
        if self.bars is None:
            if printed != value:
                raise ValueError("Unexpected print content")
        elif len(pages) == 1:
            self.bars.check(printed[offset : len(printed) - len(suffix)], pages[0]["shapes"])
        else:
            raise ValueError("Unexpected chart pages")


def prepare(
    ext: str, data: bytes, resources: dict[str, str]
) -> tuple[bytes, dict[str, str], list[PageContent]]:
    if ext in ("md", "html"):
        if ext == "md":
            from app.services.artifacts.conversions import markdown

            source, assets, expected, _ = markdown(data, resources)
        else:
            source, assets, expected = print_html.StaticReport(resources).prepare(data)
        if len(assets) > 8:
            raise ValueError("Too many pictures")
        return source, assets, [PageContent(expected, len(assets))]
    parts = office_checks.check_office(data, ext)
    if any(name.startswith("_xmlsignatures/") for name in parts):
        raise ValueError("Signed file")
    if ext == "docx":
        doc = ElementTree.fromstring(parts["word/document.xml"])
        return (
            print_word.fit(data),
            {},
            [PageContent(report_layout.text(doc), len(doc.findall(".//{*}drawing")))],
        )
    if ext == "xlsx":
        _, cells, _ = office_checks.sheet_values(parts)
        sheet = ElementTree.fromstring(parts["xl/worksheets/sheet1.xml"])
        if any(name.startswith("xl/media/") for name in parts) or any(
            n.get("hidden") in {"1", "true"} for n in sheet.iter()
        ):
            raise ValueError("Unsupported sheet layout")
        from app.services.document_studio import workbook

        if workbook.is_dashboard(parts):
            text, chart = workbook.print_layout(parts)
            return data, {}, [PageContent(text, 0, chart)]
        bars = print_charts.sheet(parts, cells)
        copy, text = print_sheet.layout(data, parts, cells, fit=bars is None)
        return copy, {}, [PageContent(text, 0, bars)]
    contents = []
    chart_parts: set[str] = set()
    for path in office_fields.slides(parts, "pptx"):
        root = ElementTree.fromstring(parts[path])
        if root.get("show") == "0":
            raise ValueError("Hidden slide")
        chart = None
        offset = None
        if root.find(".//{*}chart") is not None:
            chart = print_charts.slide(parts, path, root, chart_parts)
            offset = len(compact(report_layout.before_chart(root)))
        contents.append(
            PageContent(report_layout.text(root), len(root.findall(".//{*}pic")), chart, offset)
        )
    if {n for n in parts if re.fullmatch(r"ppt/charts/chart\d+\.xml", n)} != chart_parts:
        raise ValueError("Unverified chart")
    return data, {}, contents


def compare(ext: str, expected: list[PageContent], pages: list[dict]):
    if not 1 <= len(pages) <= 12 or any(not p["text"] for p in pages):
        raise ValueError("Missing content")
    if ext == "pptx":
        for slide, page in zip(expected, pages, strict=True):
            slide.check([page])
    else:
        expected[0].check(pages)


def verify_slides(original: bytes, pages: list[dict]) -> None:
    try:
        _, _, expected = prepare("pptx", original, {})
        compare("pptx", expected, pages)
    except _INVALID_DOCUMENT as exc:
        raise ValueError("Cannot verify printed slides") from exc


async def export(ext: str, data: bytes, resources: dict[str, str]) -> bytes:
    if len(data) > (MAX_EDIT_BYTES if ext in {"xlsx", "pptx", "docx"} else 4 * 1024**2):
        raise HTTPException(413, "DOCUMENT_TOO_LARGE")
    source = "md" if ext == "markdown" else ext
    pins = {key: document_engine.image(key) for key in ("print", "pdf")}

    def check_pair():
        if any(pin != document_engine.image(key) for key, pin in pins.items()):
            raise HTTPException(503, "DOCUMENT_ENGINE_CHANGED")

    try:
        content, assets, expected = await asyncio.to_thread(prepare, source, data, resources)
        check_pair()
        result = await document_engine.run("print", source, "pdf", content, assets=assets)
        check_pair()
        pages = json.loads(await document_engine.run("audit", "pdf", "pdf", result))
        check_pair()
        compare(source, expected, pages)
        return result
    except HTTPException as exc:
        if exc.status_code != 422:
            raise
        raise HTTPException(422, "CONVERSION_LOSS") from exc
    except _INVALID_DOCUMENT as exc:
        raise HTTPException(422, "CONVERSION_LOSS") from exc
