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


def presentation(horizontal, values=(1200.5, 1500, 1800.5)):
    deck = Presentation()
    slide = deck.slides.add_slide(deck.slide_layouts[6])
    slide.shapes.add_textbox(Inches(0), Inches(0), Inches(3), Inches(1)).text = "모의 매출"
    spec = ChartData()
    spec.categories = ["운임 79,000원", "표준 운임", "상한"]
    spec.add_series("매출(만 원)", values)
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


def test_printed_numbers_follow_the_declared_precision_but_the_data_and_geometry_do_not():
    values = [59.808, 66.928, 72.25]
    parts = presentation(False, values)
    chart = "ppt/charts/chart701.xml"
    text = "모의매출01020304050607080운임79,000원표준운임상한59.866.972.3단위만원"
    boxes = [[i * 20, 0, i * 20 + 10, h * 10] for i, h in enumerate(values)]

    def check(source, printed, rectangles):
        printed_documents.verify_slides(
            package(source), [{"text": printed, "images": [], "shapes": rectangles}]
        )

    check(parts, text, boxes)
    for bad in ["59.7", "59.808", "60"]:
        with pytest.raises(ValueError, match="Cannot verify printed slides"):
            check(parts, text.replace("59.8", bad), boxes)
    with pytest.raises(ValueError, match="Cannot verify printed slides"):
        check(parts, text.replace("72.3", "72.2"), boxes)
    with pytest.raises(ValueError, match="Cannot verify printed slides"):
        check(
            parts,
            text,
            [[i * 20, 0, i * 20 + 10, h * 10] for i, h in enumerate([59.8, 66.9, 72.3])],
        )
    for old, new in [(b"59.808", b"59.809"), (b'sourceLinked="0"', b'sourceLinked="1"')]:
        assert old in parts[chart]
        with pytest.raises(ValueError, match="Cannot verify printed slides"):
            check({**parts, chart: parts[chart].replace(old, new)}, text, boxes)


def test_explicit_bullets_count_once_per_paragraph_before_and_after_the_chart():
    parts = presentation(False)
    path = "ppt/slides/slide1.xml"
    bullet = '<a:pPr><a:buChar char="•"/></a:pPr>'.encode()
    parts[path] = parts[path].replace(b"<a:p><a:r>", b"<a:p>" + bullet + b"<a:r>")
    assert parts[path].count(bullet) == 2
    slide = package(parts)
    chart = "05001,0001,5002,000운임79,000원표준운임상한1,200.51,500.01,800.5"
    boxes = [[i * 20, 0, i * 20 + 10, h] for i, h in enumerate([120.05, 150, 180.05])]

    def verify(text):
        printed_documents.verify_slides(slide, [{"text": text, "images": [], "shapes": boxes}])

    verify("•모의매출" + chart + "•단위만원")
    for prefix, suffix in [
        ("모의매출", "•단위만원"),
        ("•모의매출", "단위만원"),
        ("•모의매출", "•단위억원"),
        ("•모의매출", "단위•만원"),
        ("•모의매출•", "단위만원"),
    ]:
        with pytest.raises(ValueError, match="Cannot verify printed slides"):
            verify(prefix + chart + suffix)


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


@pytest.mark.asyncio
async def test_pdf_confirmation_checks_each_slide_against_the_pinned_version(monkeypatch):
    import json
    from types import SimpleNamespace
    from unittest.mock import AsyncMock, MagicMock
    from uuid import uuid4

    from fastapi import HTTPException

    from app.services.artifacts import chat_revisions as chat

    db, ctx, cid, run = MagicMock(), MagicMock(), uuid4(), uuid4()
    base = SimpleNamespace(id=uuid4(), sha256="b" * 64, version_number=3)
    saved = SimpleNamespace(id=uuid4(), sha256="d" * 64)
    ref = SimpleNamespace(
        id=uuid4(),
        display_name="겨울.pptx",
        current_version_id=base.id,
        conversation_id=cid,
        extension="pptx",
    )
    target = SimpleNamespace(id=uuid4(), extension="pdf", conversation_id=cid)
    receipt = {"artifact_id": str(target.id), "version_id": str(saved.id), "sha256": saved.sha256}
    monkeypatch.setattr(chat, "active", AsyncMock(return_value=[]))
    monkeypatch.setattr(chat, "find_one", AsyncMock(return_value=ref))
    monkeypatch.setattr(chat.conversions, "targets", lambda fmt: ["pdf"])
    monkeypatch.setattr(chat.conversions, "convert", AsyncMock(return_value=(receipt, False)))
    monkeypatch.setattr(
        chat.proposals,
        "source",
        AsyncMock(side_effect=lambda d, c, i: ref if i == ref.id else target),
    )
    monkeypatch.setattr(
        chat.proposals,
        "version",
        AsyncMock(side_effect=lambda d, i, v: base if v == base.id else saved),
    )
    deck = Presentation()
    for title in ("모의 매출", "예상 탑승 인원"):
        slide = deck.slides.add_slide(deck.slide_layouts[6])
        slide.shapes.add_textbox(Inches(0), Inches(0), Inches(3), Inches(1)).text = title
    buf = BytesIO()
    deck.save(buf)
    source = strip_printer_settings(buf.getvalue())
    read = AsyncMock(side_effect=lambda doc, v, h: source if doc is ref else b"%PDF-1.7")
    monkeypatch.setattr(chat.file_proposals, "read_verified_version", read)
    audit = AsyncMock()
    monkeypatch.setattr(chat.document_engine, "run", audit)

    async def check(*titles):
        audit.return_value = json.dumps([{"text": t, "images": []} for t in titles]).encode()
        return await chat.export_pdf(db, ctx, cid, run, ref.display_name, base.id, describe=True)

    report = await check("모의매출", "예상탑승인원")
    assert "2쪽" in report and "각 장" in report and "제목" in report and "일치합니다" in report
    assert "글자 위치" in report and "쪽 경계" in report
    assert "매출" not in report and "탑승" not in report
    read.assert_any_await(target, saved, saved.sha256)
    read.assert_any_await(ref, base, base.sha256)
    for titles in [("모의매출", "예상탑승인월"), ("예상탑승인원", "모의매출"), ("모의매출",)]:
        report = await check(*titles)
        assert f"{len(titles)}쪽" in report and "일치합니다" not in report and "저장 완료" in report
    read.side_effect = [b"%PDF-1.7", HTTPException(403, "private")]
    report = await check("모의매출", "예상탑승인원")
    assert "2쪽" in report and "일치합니다" not in report and "private" not in report
