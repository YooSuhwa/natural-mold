"""One-page analysis with native chart, typed inputs, a linked summary and repeatable edits."""

import io
import re
from datetime import UTC, datetime

from defusedxml import ElementTree
from xlsxwriter import Workbook

from app.services.artifacts import document_properties, office_checks
from app.services.document_studio import theme as t
from app.services.document_studio.models import Analysis

SHEET = "분석"
HEADER = 4
TOTAL = "합계"
TAG = b"moldy.analysis.v1"
SHEET_PATH = "xl/worksheets/sheet1.xml"
INPUT = re.compile(r"([BCEF])([5-9]|1[0-2])")


def render(title: str, spec: Analysis) -> bytes:
    output = io.BytesIO()
    book = Workbook(
        output, {"constant_memory": True, "strings_to_formulas": False, "strings_to_urls": False}
    )
    book.set_properties(
        {"title": title, "author": "몰디", "comments": TAG.decode(), "created": datetime.now(UTC)}
    )
    sheet = book.add_worksheet(SHEET)
    sheet.set_landscape()
    sheet.set_paper(9)
    sheet.set_margins(0.28, 0.28, 0.32, 0.32)
    sheet.fit_to_pages(1, 1)
    sheet.center_horizontally()
    sheet.set_tab_color("#" + t.TEAL)
    sheet.hide_gridlines(2)
    sheet.freeze_panes(HEADER, 1)
    sheet.set_column(0, 5, 20)
    sheet.set_column(0, 0, 22)
    body = spec.body()
    end = HEADER + len(body)
    summary = end + int(spec.total)
    sheet.print_area(0, 0, summary + 14, 5)

    def style(size, bg, fg, bold=False, align="left", num=False):
        props = {
            "font_name": t.FONT,
            "font_size": size,
            "bold": bold,
            "font_color": "#" + fg,
            "bg_color": "#" + bg,
            "valign": "vcenter",
            "align": align,
            "indent": int(align != "center"),
        }
        if num:
            props["num_format"] = t.NUMBER
        return book.add_format(props)

    def band(row, height, text, fmt):
        sheet.set_row(row, height)
        sheet.merge_range(row, 0, row, 5, text, fmt)

    band(0, 23, spec.period, style(11, t.DEEP, t.MINT, True))
    band(1, 37, title, style(21, t.DEEP, t.PAPER, True))
    band(2, 25, spec.note, style(10, t.LIGHT, t.MUTED))
    sheet.set_row(3, 27)
    header = style(11, t.TEAL, t.PAPER, True, "center")
    sheet.write_row(3, 0, spec.headers, header)
    for r, row in enumerate(body, HEADER):
        shade = t.PAPER if r % 2 == 0 else t.LIGHT
        sheet.set_row(r, 23)
        sheet.write_string(r, 0, str(row[0]), style(11, shade, t.INK, True))
        fmt = style(11, shade, t.TEAL, False, "right", True)
        for c in (1, 2, 4, 5):
            sheet.write_number(r, c, int(row[c]), fmt)
        sheet.write_formula(
            r, 3, f"=B{r + 1}*C{r + 1}", style(11, shade, t.INK, True, "right", True), int(row[3])
        )

    totals = spec.sums()

    def sum_formula(c: int) -> str:
        col = chr(65 + c)
        return f"=SUM({col}{HEADER + 1}:{col}{end})"

    if spec.total:
        sheet.set_row(end, 27)
        sheet.write_string(end, 0, TOTAL, style(12, t.MINT, t.INK, True))
        for c in (1, 2, 3, 4, 5):
            fmt = style(12, t.MINT, t.INK, True, "right", True)
            if c in (1, 3, 4):
                sheet.write_formula(end, c, sum_formula(c), fmt, totals[(1, 3, 4).index(c)])
            else:
                sheet.write_blank(end, c, None, fmt)
    sheet.set_row(summary, 23)
    sheet.set_row(summary + 1, 32)
    for i, c in enumerate((1, 3, 4)):
        sheet.merge_range(
            summary,
            i * 2,
            summary,
            i * 2 + 1,
            spec.headers[c] + " 합계",
            style(10, t.DEEP, t.MINT, True),
        )
    for i, c in enumerate((1, 3, 4)):
        fmt = style(18, t.DEEP, t.ORANGE if i == 0 else t.PAPER, True, "left", True)
        sheet.merge_range(summary + 1, i * 2, summary + 1, i * 2 + 1, "", fmt)
        sheet.write_formula(summary + 1, i * 2, sum_formula(c), fmt, totals[i])

    chart = book.add_chart({"type": "column"})
    if chart is None:
        raise ValueError("Missing Excel chart writer")
    chart.add_series(
        {
            "name": spec.headers[1],
            "categories": [SHEET, HEADER, 0, end - 1, 0],
            "values": [SHEET, HEADER, 1, end - 1, 1],
            "categories_data": [r[0] for r in body],
            "values_data": [r[1] for r in body],
            "gap": 110,
            "fill": {"color": "#" + t.TEAL},
            "border": {"none": True},
            "data_labels": {
                "value": True,
                "position": "outside_end",
                "num_format": t.NUMBER,
                "font": {"name": t.FONT, "bold": True, "size": 11, "color": "#" + t.INK},
            },
        }
    )
    chart.set_title(
        {"name": spec.headers[1], "name_font": {"name": t.FONT, "size": 13, "color": "#" + t.INK}}
    )
    chart.set_legend({"none": True})
    chart.set_x_axis(
        {"num_font": {"name": t.FONT, "bold": True, "color": "#" + t.INK}, "line": {"none": True}}
    )
    chart.set_y_axis(
        {
            "min": 0,
            "num_format": "#,##0",
            "num_font": {"name": t.FONT, "size": 9, "color": "#" + t.MUTED},
            "major_gridlines": {"visible": True, "line": {"color": "#D2E1DE"}},
        }
    )
    chart.set_chartarea({"border": {"none": True}})
    chart.set_size({"width": 858, "height": 245})
    sheet.insert_chart(summary + 2, 0, chart)
    book.close()
    raw = output.getvalue()
    return document_properties.office(raw, office_checks.read_package(raw))


def is_dashboard(parts: dict[str, bytes]) -> bool:
    return TAG in parts.get("docProps/core.xml", b"")


def parse(parts: dict[str, bytes]) -> tuple[str, Analysis]:
    if not is_dashboard(parts):
        raise ValueError("Expected an analysis workbook")
    _, values, formulas = office_checks.sheet_values(parts)
    rows = []
    for i in range(5, 13):
        if f"D{i}" not in formulas or not formulas[f"D{i}"].startswith("B"):
            break
        rows.append([values[f"A{i}"], *(int(values[f"{c}{i}"]) for c in "BCEF")])
    title = values["A2"]
    spec = Analysis.model_validate(
        {
            "studio": 1,
            "kind": "xlsx",
            "period": values["A1"],
            "note": values["A3"],
            "headers": [values[c + "4"] for c in "ABCDEF"],
            "rows": rows,
            "total": values.get(f"A{len(rows) + 5}") == TOTAL,
        }
    )
    reference = office_checks.read_package(render(title, spec))
    original = parts["docProps/core.xml"]
    timestamps = rb"(<dcterms:(?:created|modified) [^>]+>)[^<]*"
    if re.sub(timestamps, rb"\1", reference["docProps/core.xml"]) != re.sub(
        timestamps, rb"\1", original
    ):
        raise ValueError("Analysis properties changed")
    reference["docProps/core.xml"] = original
    if len(title) > 40 or not title or reference != parts:
        raise ValueError("Analysis workbook was changed outside the editor")
    return title, spec


def check(data: bytes, title: str, spec: Analysis) -> None:
    parts = office_checks.check_office(data, "xlsx")
    if parse(parts) != (title, spec):
        raise ValueError("Missing or changed analysis data")
    sheet = ElementTree.fromstring(parts[SHEET_PATH])
    if (
        sheet.find("{*}sheetViews/{*}sheetView[@showGridLines='0']/{*}pane[@state='frozen']")
        is None
        or sheet.find("{*}sheetPr/{*}tabColor") is None
        or sheet.find("{*}pageSetup[@orientation='landscape']") is None
        or "xl/charts/chart1.xml" not in parts
        or any(
            c.get("s", "0") == "0" for c in sheet.findall(".//{*}c") if c.find("{*}v") is not None
        )
    ):
        raise ValueError("Incomplete analysis layout")


def fields(parts: dict[str, bytes]) -> list[dict]:
    _, spec = parse(parts)
    items = [{"index": 0, "kind": "total", "sheet": SHEET, "value": "on" if spec.total else "off"}]
    for n, row in enumerate(spec.rows, 5):
        for col, value in zip("BCEF", row[1:], strict=True):
            items.append(
                {
                    "index": len(items),
                    "sheet": SHEET,
                    "kind": "number",
                    "address": f"{col}{n}",
                    "label": f"{row[0]} · {spec.headers[ord(col) - 65]}",
                    "value": str(value),
                }
            )
    return items


def edit(data: bytes, edits: list[dict]) -> bytes:
    parts = office_checks.check_office(data, "xlsx")
    title, spec = parse(parts)
    rows = [list(r) for r in spec.rows]
    total = spec.total
    for c in edits:
        if c["kind"] == "total":
            if c["after"] not in ("on", "off") or (c["before"] == "on") != spec.total:
                raise ValueError("Invalid total")
            total = c["after"] == "on"
            continue
        match = INPUT.fullmatch(c["address"])
        if not match or str(rows[int(match[2]) - 5]["BCEF".index(match[1]) + 1]) != c["before"]:
            raise ValueError("Invalid analysis cell")
        rows[int(match[2]) - 5]["BCEF".index(match[1]) + 1] = int(c["after"])
    after = Analysis.model_validate({**spec.model_dump(), "rows": rows, "total": total})
    data = document_properties.replace_parts(
        render(title, after), {"docProps/core.xml": parts["docProps/core.xml"]}
    )
    check(data, title, after)
    return data


def print_layout(parts: dict[str, bytes]):
    from dataclasses import replace

    from app.services.artifacts.print_charts import columns

    _, spec = parse(parts)
    _, cells, _ = office_checks.sheet_values(parts)
    sheet = ElementTree.fromstring(parts[SHEET_PATH])
    numeric = {
        c.attrib["r"]
        for c in sheet.findall(".//{*}c")
        if c.get("t", "n") == "n" and c.find("{*}v") is not None
    }
    text = "".join(
        (f"{int(value):,}" if int(value) else "-") if cell in numeric else value
        for cell, value in cells.items()
    )
    chart = columns(parts["xl/charts/chart1.xml"], sheet=True)
    if (
        chart.labels != [r[0] for r in spec.rows]
        or chart.values != [[r[1]] for r in spec.rows]
        or chart.series != [spec.headers[1]]
        or chart.title != spec.headers[1]
    ):
        raise ValueError("Changed analysis chart")
    return text, replace(chart, series=[])
