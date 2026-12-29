"""Small controlled document specs. Never pass command flags or paths from a request."""

import asyncio
import json
import re
from typing import Annotated, Literal

from defusedxml import ElementTree
from fastapi import HTTPException
from pydantic import Field, model_validator
from sqlalchemy.ext.asyncio import AsyncSession

from app.authz.org_context import OrgContext
from app.config import settings
from app.schemas.document_editing import EditorInput
from app.services.artifacts import (
    document_engine,
    document_output,
    document_properties,
    office_checks,
    report_layout,
    slide_layout,
)
from app.services.artifacts.slide_charts import SlideChart
from app.services.document_jobs import DOCUMENT_MIMES, document_mime

Text = Annotated[str, Field(min_length=1, max_length=500, pattern=r"^[^\x00-\x1f]+$")]


WordCell = Annotated[str, Field(max_length=120, pattern=r"^[^\x00-\x1f|\[\]<>*_~`\\]*$")]


class WordTable(EditorInput):
    headers: list[WordCell] = Field(min_length=1, max_length=6)
    rows: list[Annotated[list[WordCell], Field(min_length=1, max_length=6)]] = Field(
        min_length=1, max_length=49
    )

    @model_validator(mode="after")
    def rectangular(self):
        if (
            not all(self.headers)
            or any(len(row) != len(self.headers) for row in self.rows)
            or any(cell.strip() != cell for row in [self.headers, *self.rows] for cell in row)
        ):
            raise ValueError("Check column headings and cell boundaries")
        return self

    def markdown(self):
        rows = [self.headers, ["---"] * len(self.headers), *self.rows]
        return "\n".join("| " + " | ".join(row) + " |" for row in rows)


class PlacedWordTable(WordTable):
    after_paragraph: int = Field(strict=True, ge=1, le=100)


class Word(EditorInput):
    kind: Literal["docx"]
    paragraphs: list[Text] = Field(min_length=1, max_length=100)
    table: WordTable | None = Field(default=None, exclude_if=lambda value: value is None)
    tables: list[PlacedWordTable] | None = Field(
        default=None,
        min_length=1,
        max_length=report_layout.MAX_TABLES,
        exclude_if=lambda value: value is None,
    )

    @model_validator(mode="after")
    def positioned(self):
        if self.tables:
            indices = [t.after_paragraph for t in self.tables]
            if self.table or indices != sorted(set(indices)) or indices[-1] > len(self.paragraphs):
                raise ValueError("Use one table per paragraph in document order")
        return self

    def content(self) -> list[str | WordTable]:
        placed: dict[int, WordTable] = {t.after_paragraph: t for t in self.tables or []}
        if self.table:
            placed[len(self.paragraphs)] = self.table
        items: list[str | WordTable] = []
        for index, paragraph in enumerate(self.paragraphs, 1):
            items.append(paragraph)
            if index in placed:
                items.append(placed[index])
        return items


class Slide(EditorInput):
    title: Annotated[Text, Field(max_length=22)]
    lines: list[Annotated[Text, Field(max_length=30)]] = Field(min_length=1, max_length=5)

    chart: SlideChart | None = Field(default=None, exclude_if=lambda v: v is None)

    @model_validator(mode="after")
    def fit_chart(self):
        if self.chart and len(self.lines) > 1:
            raise ValueError("Chart slides have one caption")
        return self


class Slides(EditorInput):
    kind: Literal["pptx"]
    slides: list[Slide] = Field(min_length=1, max_length=30)

    def pages(self) -> list[tuple[list[str], SlideChart | None]]:
        return [([slide.title, *slide.lines], slide.chart) for slide in self.slides]


class Formula(EditorInput):
    formula: str = Field(pattern=r"^([A-Z]\d{1,3}\*[A-Z]\d{1,3}|SUM\([A-Z]\d{1,3}:[A-Z]\d{1,3}\))$")


class ColumnChart(EditorInput):
    title: str = Field(min_length=1, max_length=28, pattern=r"^[가-힣a-zA-Z0-9 _()-]+$")
    series: int = Field(strict=True, ge=1, le=2)
    end_row: int = Field(strict=True, ge=3, le=13)


class Sheet(EditorInput):
    kind: Literal["xlsx"]
    sheet: str = Field(pattern=r"^[가-힣a-zA-Z0-9 _-]{1,31}$")
    rows: list[
        Annotated[
            list[
                Text | Annotated[int, Field(strict=True, ge=-(10**12), le=10**12)] | Formula | None
            ],
            Field(min_length=1, max_length=26),
        ]
    ] = Field(min_length=1, max_length=300)

    chart: ColumnChart | None = Field(default=None, exclude_if=lambda v: v is None)

    @model_validator(mode="after")
    def typed_cells(self):
        if any(isinstance(v, str) and v.lstrip().startswith("=") for row in self.rows for v in row):
            raise ValueError("Use a typed formula")
        if self.chart:
            header, *rows = self.rows
            end, width = self.chart.end_row, self.chart.series + 1
            if (
                not width <= len(header) <= 6
                or not end <= len(self.rows) <= end + 1
                or any(len(row) != len(header) for row in rows)
                or any(not isinstance(h, str) or not h.strip() or len(h) > 12 for h in header)
                or len(set(map(str, header))) != len(header)
                or self.sheet.strip() != self.sheet
            ):
                raise ValueError("Invalid chart dimensions or headings")
            for row in rows:
                if (
                    not isinstance(row[0], str)
                    or not row[0].strip()
                    or len(row[0]) > 10
                    or any(isinstance(v, str) and len(v) > 12 for v in row)
                ):
                    raise ValueError("Invalid chart label")
            if len({str(row[0]) for row in rows[: end - 1]}) != end - 1 or any(
                type(val) is not int for row in rows[: end - 1] for val in row[1:width]
            ):
                raise ValueError("Use unique categories and integer data")
        return self


class OfficeRequest(document_output.OutputRequest):
    title: str = Field(
        min_length=1, max_length=64, pattern=r"^[가-힣a-zA-Z0-9][가-힣a-zA-Z0-9 _()-]*$"
    )
    document: Word | Slides | Sheet = Field(discriminator="kind")


def page(slide: Slide) -> dict:
    elements = []
    for i, text in enumerate([slide.title, *slide.lines]):
        elements.append(
            {
                "type": "text",
                **slide_layout.position(i),
                "paragraphs": [
                    {
                        "runs": [
                            {
                                "text": text,
                                "sizePt": 24 if not i else 17,
                                "bold": not i,
                                "color": "#123248",
                                "font": "NanumGothic",
                            }
                        ]
                    }
                ],
            }
        )
    if slide.chart:
        elements.append(slide.chart.spec())
    return {"background": "#FFFFFF", "elements": elements}


def prepare(req: OfficeRequest) -> tuple[str, bytes]:
    doc = req.document
    if isinstance(doc, Word):
        if any(re.search(r"[\[\]<>*_~`\\]|^\s*(?:[#>+-]|\d+\.)", p) for p in doc.paragraphs):
            raise HTTPException(422, "UNSUPPORTED_MARKUP")
        blocks = ["# " + req.title]
        blocks.extend(item if isinstance(item, str) else item.markdown() for item in doc.content())
        return "md", "\n\n".join(blocks).encode()
    if isinstance(doc, Slides):
        spec = {"pages": [page(s) for s in doc.slides]}
    else:
        rows = [["=" + v.formula if isinstance(v, Formula) else v for v in row] for row in doc.rows]
        spec = {"sheets": [{"name": doc.sheet, "rows": rows}]}
    return "json", json.dumps(spec, ensure_ascii=False).encode()


def verify(req: OfficeRequest, data: bytes) -> None:
    doc = req.document
    ext = doc.kind
    document_mime("result." + ext, DOCUMENT_MIMES[ext], data)
    parts = office_checks.check_office(data, ext)

    if isinstance(doc, Word):
        root = ElementTree.fromstring(parts["word/document.xml"])
        content = doc.content()
        grids = [[v.headers, *v.rows] for v in content if isinstance(v, WordTable)]
        office_checks.check_word_tables(root, grids)
        expected_text = [req.title]
        for item in content:
            if isinstance(item, str):
                expected_text.append(item)
            else:
                expected_text.extend(v for row in [item.headers, *item.rows] for v in row if v)
        actual_text = [t.text for t in root.findall(".//{*}t") if t.text]
        if actual_text != expected_text:
            raise ValueError("Word content mismatch")
        if doc.tables and [k for k, _ in report_layout.blocks(root)] != [
            "paragraph",
            *("paragraph" if isinstance(v, str) else "table" for v in content),
        ]:
            raise ValueError("Word content mismatch")
    elif isinstance(doc, Slides):
        if slide_layout.corrections(parts, doc.pages()):
            raise ValueError("Slide layout mismatch")
    else:
        name, cells, formulas = office_checks.sheet_values(parts)
        expected = {}
        for r, row in enumerate(doc.rows, 1):
            for c, value in enumerate(row):
                if value is not None:
                    expected[f"{chr(65 + c)}{r}"] = (
                        "=" + value.formula if isinstance(value, Formula) else str(value)
                    )
        actual = {
            a: "=" + formulas[a] if a in formulas else v
            for a, v in cells.items()
            if v or a in formulas
        }
        if name != doc.sheet or actual != expected:
            raise ValueError("Cell mismatch")
        if doc.chart:
            verify_chart(parts, doc, doc.chart)
        elif any(path.startswith("xl/charts/chart") for path in parts):
            raise ValueError("Unexpected chart")


def verify_chart(parts: dict, doc: Sheet, chart: ColumnChart):
    paths = [p for p in parts if p.startswith("xl/charts/chart") and p.endswith(".xml")]
    if paths != ["xl/charts/chart1.xml"]:
        raise ValueError("Missing chart")
    root = ElementTree.fromstring(parts[paths[0]])
    labels = root.findall(".//{*}title//{*}t")
    series = root.findall(".//{*}barChart/{*}ser")
    if "".join(n.text or "" for n in labels) != chart.title or len(series) != chart.series:
        raise ValueError("Chart content changed")
    for index, item in enumerate(series, 1):
        col = chr(65 + index)
        if (
            item.findtext("{*}tx/{*}v") != doc.rows[0][index]
            or (item.findtext("{*}val/{*}numRef/{*}f") or "").split("!")[-1].replace("$", "")
            != f"{col}2:{col}{chart.end_row}"
            or (item.findtext("{*}cat/{*}strRef/{*}f") or "").split("!")[-1].replace("$", "")
            != f"A2:A{chart.end_row}"
        ):
            raise ValueError("Chart references changed")
    drawing = ElementTree.fromstring(parts.get("xl/drawings/drawing1.xml", b"<missing/>"))
    anchors = drawing.findall("{*}twoCellAnchor")
    if len(anchors) != 1 or len(drawing) != 1:
        raise ValueError("Missing chart anchor")
    anchor = anchors[0]
    if (
        anchor.findtext("{*}from/{*}col") != "0"
        or anchor.findtext("{*}from/{*}row") != str(chart.end_row + 2)
        or anchor.findtext("{*}to/{*}col") != "7"
        or anchor.findtext("{*}to/{*}row") != str(chart.end_row + 17)
        or any(
            node.text != "0"
            for key in ("colOff", "rowOff")
            for node in anchor.findall(".//{*}" + key)
        )
    ):
        raise ValueError("Chart exceeds print area")
    workbook = ElementTree.fromstring(parts["xl/workbook.xml"])
    sheet = ElementTree.fromstring(parts["xl/worksheets/sheet1.xml"])
    rel = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
    for parent, kind, path, target in [
        (sheet, "drawing", "xl/worksheets/_rels/sheet1.xml.rels", "../drawings/drawing1.xml"),
        (anchor, "chart", "xl/drawings/_rels/drawing1.xml.rels", "../charts/chart1.xml"),
    ]:
        references = parent.findall(".//{*}" + kind)
        links = ElementTree.fromstring(parts.get(path, b"<missing/>"))
        if (
            len(references) != 1
            or len(links) != 1
            or not links[0].get("Id")
            or links[0].get("Id") != references[0].get("{" + rel + "}id")
            or links[0].get("Type") != rel + "/" + kind
            or links[0].get("Target") != target
        ):
            raise ValueError("Detached chart")
    setup = sheet.find("{*}pageSetup")
    fit = sheet.find("{*}sheetPr/{*}pageSetUpPr")
    areas = [
        n.text
        for n in workbook.findall(".//{*}definedName")
        if n.get("name") == "_xlnm.Print_Area" and n.get("localSheetId") == "0"
    ]
    if (
        setup is None
        or setup.get("paperSize") != "9"
        or setup.get("orientation") != "landscape"
        or setup.get("fitToWidth", "1") != "1"
        or setup.get("fitToHeight", "1") != "1"
        or fit is None
        or fit.get("fitToPage") not in ("1", "true")
        or areas != [f"'{doc.sheet}'!$A$1:$H${chart.end_row + 22}"]
    ):
        raise ValueError("Print area changed")


def finalize(body: OfficeRequest, data: bytes) -> bytes:
    parts = office_checks.check_office(data, body.document.kind)
    result = document_properties.office(data, parts)
    verify(body, result)
    return result


def charts_enabled(body: OfficeRequest) -> bool:
    doc = body.document
    if isinstance(doc, Sheet) and doc.chart:
        return settings.document_sheet_charts_enabled
    if isinstance(doc, Slides) and any(slide.chart for slide in doc.slides):
        return settings.document_slide_charts_enabled
    return True


async def build_document(body: OfficeRequest) -> bytes:
    ext = body.document.kind
    source, payload = prepare(body)
    doc = body.document
    if not charts_enabled(body):
        raise HTTPException(503, "DOCUMENT_ENGINE_UNAVAILABLE")
    image = settings.document_engine_image
    result = await document_engine.run("create", source, ext, payload)
    if isinstance(doc, Sheet) and doc.chart:
        if image != settings.document_engine_image:
            raise HTTPException(503, "DOCUMENT_ENGINE_CHANGED")
        chart = {
            "end": doc.chart.end_row,
            "columns": chr(65 + doc.chart.series),
            "last": chr(64 + len(doc.rows[0])),
            "title": doc.chart.title,
        }
        result = await document_engine.run("chart", ext, ext, result, changes=[chart])
    try:
        if isinstance(doc, Slides):
            result = await asyncio.to_thread(slide_layout.restore, result, doc.pages())
        result = await asyncio.to_thread(finalize, body, result)
    except ValueError:
        raise HTTPException(422, "DOCUMENT_VALIDATION_FAILED") from None
    return result


async def generate(db: AsyncSession, context: OrgContext, body: OfficeRequest):
    ext = body.document.kind

    return await document_output.publish(
        db,
        context,
        body,
        operation="office_generation",
        name=f"{body.title}.{ext}",
        mime=DOCUMENT_MIMES[ext],
        build=lambda: build_document(body),
        generation_target=ext,
        metadata={"engine": settings.document_engine_image, "spec_revision": 1},
    )
