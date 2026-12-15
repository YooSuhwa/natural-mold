"""Compare printed slide data against the chart, linked sheet, text order and bar geometry."""

from io import BytesIO
from zipfile import ZIP_DEFLATED, ZipFile

import pytest
from pptx import Presentation
from pptx.chart.data import ChartData
from pptx.chart.plot import BarPlot
from pptx.enum.chart import XL_CHART_TYPE, XL_LABEL_POSITION
from pptx.shapes.graphfrm import GraphicFrame
from pptx.util import Inches

from app.services.artifacts import printed_documents
from app.services.document_studio.authored import strip_printer_settings


def package(parts):
    data = BytesIO()
    with ZipFile(data, "w", ZIP_DEFLATED) as z:
        for name, body in parts.items():
            z.writestr(name, body)
    return data.getvalue()


def entries(data):
    with ZipFile(BytesIO(data)) as z:
        return {name: z.read(name) for name in z.namelist()}


def presentation(horizontal):
    deck = Presentation()
    slide = deck.slides.add_slide(deck.slide_layouts[6])
    slide.shapes.add_textbox(Inches(0), Inches(0), Inches(3), Inches(1)).text = "모의 매출"
    spec = ChartData()
    spec.categories = ["운임 79,000원", "표준 운임", "상한"]
    spec.add_series("매출(만 원)", (1200.5, 1500, 1800.5))
    kind = XL_CHART_TYPE.BAR_CLUSTERED if horizontal else XL_CHART_TYPE.COLUMN_CLUSTERED
    slide.shapes.add_chart(kind, Inches(0), Inches(1), Inches(4), Inches(2), spec)
    frame = slide.shapes[-1]
    assert isinstance(frame, GraphicFrame)
    graph = frame.chart
    graph.has_legend = False
    plot = graph.plots[0]
    assert isinstance(plot, BarPlot)
    plot.has_data_labels = True
    labels = plot.data_labels
    labels.position = XL_LABEL_POSITION.OUTSIDE_END
    labels.number_format = "#,##0.0"
    slide.shapes.add_textbox(Inches(0), Inches(4), Inches(5), Inches(1)).text = "단위 만 원"
    data = BytesIO()
    deck.save(data)
    parts = {}
    for name, body in entries(strip_printer_settings(data.getvalue())).items():
        for key in ["chart1.xml", "Microsoft_Excel_Sheet1.xlsx"]:
            new = key.replace("1.", "701.")
            name = name.replace(key, new)
            body = body.replace(key.encode(), new.encode())
        parts[name] = body
    return parts


@pytest.mark.parametrize("horizontal", [True, False])
def test_slide_series_can_follow_an_interleaved_chart_with_nonsequential_part_id(horizontal):
    data = package(presentation(horizontal))
    source, _, expected = printed_documents.prepare("pptx", data, {})
    assert source == data and len(expected) == 1
    text = "모의매출05001,0001,5002,000운임79,000원표준운임상한1,200.51,500.01,800.5단위만원"
    values = [120.05, 150, 180.05]
    boxes = [
        [10, i * 20, 10 + length, i * 20 + 10]
        if horizontal
        else [i * 20, 10, i * 20 + 10, 10 + length]
        for i, length in enumerate(values)
    ]

    def check(caption, bars):
        printed_documents.compare(
            "pptx", expected, [{"text": caption, "images": [], "shapes": bars}]
        )

    check(text, list(reversed(boxes)))
    for bad in [
        text.replace("1,200.5", "1,200.4"),
        text.replace("1,500.0", "1,500"),
        text.replace("단위만원", ""),
        text.replace("1,000", "1,100"),
        text.replace("표준운임", "다른운임"),
        text.replace("상한", "").replace("단위", "상한단위"),
    ]:
        with pytest.raises(ValueError, match="labels|printed chart|scale|Printed text"):
            check(bad, boxes)
    changed = [b.copy() for b in boxes]
    changed[1][2 if horizontal else 3] += 5
    for bad_boxes in [changed, boxes[:-1], [[y, x, t, r] for x, y, r, t in boxes]]:
        with pytest.raises(ValueError, match="heights"):
            check(text, bad_boxes)


def test_slide_print_rejects_external_misdirected_duplicate_and_stale_sources():
    parts = presentation(True)
    chart = "ppt/charts/chart701.xml"
    rel = "ppt/slides/_rels/slide1.xml.rels"
    book = "ppt/embeddings/Microsoft_Excel_Sheet701.xlsx"
    embedded = entries(parts[book])
    sheet = "xl/worksheets/sheet1.xml"
    assert b"1200.5" in parts[chart] and b"1200.5" in embedded[sheet]
    embedded[sheet] = embedded[sheet].replace(b"1200.5", b"1200.6")
    for key, damaged in [
        (rel, parts[rel].replace(b"../charts/", b"../../ppt/charts/")),
        (
            rel,
            parts[rel].replace(b'Target="../charts/', b'TargetMode="External" Target="../charts/'),
        ),
        (rel, parts[rel].replace(b"chart701.xml", b"chart702.xml")),
        ("ppt/charts/chart2.xml", parts[chart]),
        (chart, parts[chart].replace(b"1200.5", b"1200.7")),
        (chart, parts[chart].replace(b"$B$4", b"$B$8")),
        (book, package(embedded)),
    ]:
        assert damaged != parts.get(key)
        with pytest.raises(ValueError, match="chart|workbook|relationship"):
            printed_documents.prepare("pptx", package({**parts, key: damaged}), {})
