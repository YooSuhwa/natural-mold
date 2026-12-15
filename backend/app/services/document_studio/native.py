"""Editable slide objects and chart data. The workbook writer adapts Slide Master (NOTICES.md)."""

import io
import re
import zipfile

from pptx.chart.data import CategoryChartData
from pptx.dml.color import RGBColor
from pptx.enum.chart import XL_CHART_TYPE, XL_DATA_LABEL_POSITION, XL_TICK_MARK
from pptx.enum.text import PP_ALIGN
from pptx.oxml.xmlchemy import OxmlElement
from pptx.util import Pt
from xlsxwriter import Workbook

from app.services.artifacts import document_properties, office_checks
from app.services.document_studio import theme as t
from app.services.document_studio.layout import Page, fill, typeface, width
from app.services.document_studio.models import Analysis
from app.services.document_studio.report import format_grid

EMBEDDED = "ppt/embeddings/Microsoft_Excel_Worksheet1.xlsx"


def worksheet(spec: Analysis) -> bytes:
    output = io.BytesIO()
    book = Workbook(
        output, {"in_memory": True, "strings_to_formulas": False, "strings_to_urls": False}
    )
    book.set_properties({"author": "몰디"})
    sheet = book.add_worksheet("Sheet1")
    sheet.set_column("A:B", 20)
    sheet.write_string(0, 0, "")
    sheet.write_string(0, 1, spec.headers[1])
    for i, row in enumerate(spec.rows, 1):
        sheet.write_string(i, 0, row[0])
        sheet.write_number(i, 1, row[1])
    book.close()
    data = output.getvalue()
    return document_properties.office(data, office_checks.read_package(data))


def package(raw: bytes, spec: Analysis) -> bytes:
    with zipfile.ZipFile(io.BytesIO(raw)) as z:
        parts = {n: z.read(n) for n in z.namelist()}
    del parts["ppt/printerSettings/printerSettings1.bin"]
    del parts["docProps/thumbnail.jpeg"]
    for name in ("[Content_Types].xml", "ppt/_rels/presentation.xml.rels", "_rels/.rels"):
        parts[name] = re.sub(
            rb"<(?:Relationship |Default |Override )[^<>]*"
            rb"(?:printerSettings|thumbnail\.jpeg)[^<>]*/>",
            b"",
            parts[name],
        )
    old = b"Microsoft_Excel_Sheet1.xlsx"
    rel = "ppt/charts/_rels/chart1.xml.rels"
    parts[rel] = parts[rel].replace(old, b"Microsoft_Excel_Worksheet1.xlsx")
    del parts["ppt/embeddings/" + old.decode()]
    parts[EMBEDDED] = worksheet(spec)
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as z:
        for path, body in parts.items():
            z.writestr(path, body)
    data = buf.getvalue()
    return document_properties.office(data, office_checks.check_office(data, "pptx"))


def columns(page: Page, spec: Analysis, focus: str):
    data = CategoryChartData()
    data.categories = [r[0] for r in spec.rows]
    data.add_series(spec.headers[1], [r[1] for r in spec.rows])
    page.place(38, 163, 559, 271)
    frame = page.shapes.add_chart(
        XL_CHART_TYPE.COLUMN_CLUSTERED, Pt(38), Pt(163), Pt(559), Pt(271), data
    )
    frame.name = spec.headers[1]
    chart = frame.chart
    chart.has_title = False
    chart.has_legend = False
    chart.font.name = t.FONT
    chart.font.size = Pt(12)
    chart.font.color.rgb = RGBColor.from_string(t.MUTED)
    axis = chart.value_axis
    axis.minimum_scale = 0
    axis.major_tick_mark = XL_TICK_MARK.NONE
    axis.has_major_gridlines = True
    axis.major_gridlines.format.line.color.rgb = RGBColor.from_string("D4E0DD")
    chart.category_axis.major_tick_mark = XL_TICK_MARK.NONE
    chart.category_axis.tick_labels.font.size = Pt(11)
    chart.category_axis.tick_labels.font.bold = True
    plot = chart.plots[0]
    plot.gap_width = 68
    plot.has_data_labels = True
    dl = plot.data_labels
    dl.position = XL_DATA_LABEL_POSITION.OUTSIDE_END
    dl.font.size = Pt(13)
    dl.font.name = t.FONT
    dl.font.bold = True
    dl.font.color.rgb = RGBColor.from_string(t.DEEP)
    dl.show_value = True
    dl.number_format = "#,##0"
    series = chart.series[0]
    fill(series.format, t.TEAL)
    for i, r in enumerate(spec.rows):
        fill(series.points[i].format, t.ORANGE if r[0] == focus else t.TEAL)


def data_table(page: Page, spec: Analysis, focus: str):
    grid = [list(spec.headers), *format_grid(spec)]
    ht = min(37, 278 / len(grid))
    page.place(44, 134, 872, ht * len(grid))
    table = page.shapes.add_table(len(grid), 6, Pt(44), Pt(134), Pt(872), Pt(ht * len(grid))).table
    table.first_row = False
    table.horz_banding = False
    for col, w in enumerate((136, 142, 144, 162, 144, 144)):
        table.columns[col].width = Pt(w)
    for r, values in enumerate(grid):
        table.rows[r].height = Pt(ht)
        total = r == len(grid) - 1 and spec.total
        active = values[0] == focus
        for c, text in enumerate(values):
            cell = table.cell(r, c)
            shade = (
                t.DEEP
                if not r
                else t.TEAL
                if total
                else t.MINT
                if active
                else t.PAPER
                if r % 2
                else t.LIGHT
            )
            paint = t.PAPER if not r or total else t.INK
            fill(cell, shade)
            for side in ("L", "R", "T", "B"):
                line = OxmlElement("a:ln" + side)
                line.append(OxmlElement("a:noFill"))
                cell._tc.get_or_add_tcPr().insert(0, line)  # noqa: SLF001
            size = min(13 if not r else 14, (table.columns[c].width.pt - 24) / max(width(text), 1))
            typeface(
                cell.text_frame,
                text,
                size,
                paint,
                not r or active or total or not c,
                PP_ALIGN.RIGHT if c else PP_ALIGN.LEFT,
            )
            cell.margin_left = cell.margin_right = Pt(12)
            cell.margin_top = cell.margin_bottom = Pt(0)
