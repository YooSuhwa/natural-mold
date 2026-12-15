import json
from importlib import import_module
from pathlib import Path
from zipfile import ZipFile

import pytest
import reportlab


@pytest.fixture
def worker(monkeypatch, tmp_path):
    directory = Path(__file__).resolve().parents[2] / "scripts/document-engines/hangul"
    monkeypatch.syspath_prepend(str(directory))
    monkeypatch.chdir(tmp_path)
    engine = import_module("hangul_pdf")
    monkeypatch.setattr(engine, "FONT", Path(reportlab.__file__).parent / "fonts/Vera.ttf")
    return engine


def test_multiple_references_to_a_picture_and_a_painted_cell_count_separately(worker):
    with ZipFile("source.hwpx", "w") as archive:
        archive.writestr("BinData/station.png", b"station")
        archive.writestr("BinData/emblem.png", b"emblem")
        archive.writestr(
            "Contents/content.hpf",
            '<m><item id="logo" href="BinData/emblem.png"/>'
            '<item id="photo" href="BinData/station.png"/></m>',
        )
        archive.writestr(
            "Contents/header.xml",
            '<hd><borderFill id="7"><img binaryItemIDRef="logo"/></borderFill></hd>',
        )
        archive.writestr(
            "Contents/section0.xml",
            '<sec><t>Text</t><pic><img binaryItemIDRef="photo"/></pic>'
            '<pic><img binaryItemIDRef="logo"/></pic>'
            '<tbl><tr><tc borderFillIDRef="7"/></tr></tbl></sec>',
        )
    pictures = [b"emblem", b"emblem", b"station"]
    worker.compare_source(["Text"], pictures)
    for changed in (pictures[1:], pictures * 2, [b"emblem", b"station", b"station"]):
        with pytest.raises(ValueError, match="image"):
            worker.compare_source(["Text"], changed)


def figure_input(path, text="Label"):
    with ZipFile("source.hwpx", "w") as archive:
        archive.writestr(
            "Contents/section0.xml",
            "<sec><p><run><t>Title</t></run></p><p><run><polygon>"
            '<fillBrush><winBrush faceColor="#11BBAA"/></fillBrush>'
            '<pt x="0" y="0"/><pt x="1500" y="0"/><pt x="0" y="1500"/><pt x="0" y="0"/>'
            "<t>Label</t></polygon></run></p></sec>",
        )
    Path("0.svg").write_text(
        '<svg xmlns="http://www.w3.org/2000/svg" width="300" height="450">'
        f'<text x="15" y="31">Title</text>{path}<text x="25" y="62">{text}</text></svg>'
    )
    runs = [
        {"x": x, "y": y, "w": 28, "h": 12, "fontSize": 12, "text": word}
        for x, y, word in ((15, 20, "Title"), (25, 51, text))
    ]
    Path("0.json").write_text(json.dumps({"runs": runs}))


def test_export_rejects_missing_off_page_or_changed_shapes_and_labels(worker):
    triangle = '<path d="M30 50 L50 50 L30 70 L30 50 Z" fill="#11bbaa"/>'
    figure_input(triangle)
    assert worker.make_pdf().startswith(b"%PDF-")
    for path in (
        "",
        triangle.replace("L50", "L44"),
        triangle.replace("L50", "L350"),
        triangle.replace("L50", "C50"),
        triangle.replace("11bbaa", "33ffee"),
        triangle.replace("/>", ' href="https://example.org"/>'),
    ):
        figure_input(path)
        with pytest.raises(
            ValueError, match="Figure mismatch|Clipped diagram|Unsupported path|Unsupported SVG"
        ):
            worker.make_pdf()
    figure_input(triangle, "Wrong")
    with pytest.raises(ValueError, match="Lost text"):
        worker.make_pdf()


def test_verify_single_and_mixed_chart_labels_against_table_even_after_sort(worker):
    from lxml import etree

    table = """<tbl>
        <tr><tc><t>Site</t></tc><tc><t>Rate</t></tc></tr>
        <tr><tc><t>B</t></tc><tc><t>32.5%</t></tc></tr>
        <tr><tc><t>A</t></tc><tc><t>65%</t></tc></tr>
    </tbl>"""
    group = """<container><line/>
        <rect><curSz height="6500"/></rect><rect><curSz height="3250"/></rect>
        <rect><t>65.0%</t></rect><rect><t>32.5%</t></rect>
        <rect><t>A</t></rect><rect><t>B</t></rect>
    </container>"""
    for extra in ("", "<container><ellipse/></container>"):
        source = f"<sec>{table}{group}{extra}</sec>"
        worker.check_chart(etree.fromstring(source))
        with pytest.raises(ValueError, match="Stale chart"):
            worker.check_chart(etree.fromstring(source.replace("32.5%", "31.8%", 1)))
        with pytest.raises(ValueError, match="Chart size mismatch"):
            worker.check_chart(etree.fromstring(source.replace("3250", "4880")))


def test_column_chart_preserves_zero_days_at_the_studio_minimum_height(worker):
    from lxml import etree

    source = """<sec>
      <tbl><tr><tc><t>Date</t></tc><tc><t>Days</t></tc></tr>
        <tr><tc><t>1/8</t></tc><tc><t>0</t></tc></tr>
        <tr><tc><t>1/15</t></tc><tc><t>7</t></tc></tr>
        <tr><tc><t>2/5</t></tc><tc><t>2</t></tc></tr></tbl>
      <container><line/>
        <rect><curSz height="113"/></rect><rect><curSz height="8504"/></rect>
        <rect><curSz height="2430"/></rect>
        <rect><t>0</t></rect><rect><t>7</t></rect><rect><t>2</t></rect>
        <rect><t>1/8</t></rect><rect><t>1/15</t></rect><rect><t>2/5</t></rect>
        <rect><t>(단위: 일)</t></rect>
      </container></sec>"""
    worker.check_chart(etree.fromstring(source))
    for bad_height in ("0", "40", "114", "2430"):
        with pytest.raises(ValueError, match="Invalid chart value|Invalid zero column"):
            worker.check_chart(etree.fromstring(source.replace("113", bad_height)))
    with pytest.raises(ValueError, match="Chart size mismatch"):
        worker.check_chart(etree.fromstring(source.replace("2430", "3650")))
    with pytest.raises(ValueError, match="Stale chart"):
        worker.check_chart(etree.fromstring(source.replace(">0<", ">1<", 1)))

    zeros = source.replace(">7<", ">0<").replace(">2<", ">0<")
    zeros = zeros.replace("8504", "113").replace("2430", "113")
    worker.check_chart(etree.fromstring(zeros))
    with pytest.raises(ValueError, match="Invalid zero column"):
        worker.check_chart(etree.fromstring(zeros.replace("113", "8504", 1)))


def test_reject_changing_associated_integer_chart_and_unrelated_table(worker):
    from lxml import etree

    group = """<container><line/>
        <rect><curSz height="900"/></rect><rect><curSz height="1200"/></rect>
        <rect><t>9</t></rect><rect><t>12</t></rect>
        <rect><t>A</t></rect><rect><t>B</t></rect>
    </container>"""
    table = """<tbl><tr><tc><t>Label</t></tc><tc><t>Units</t></tc></tr>
       <tr><tc><t>A</t></tc><tc><t>9</t></tc></tr>
       <tr><tc><t>B</t></tc><tc><t>12</t></tc></tr></tbl>"""
    source = f"<sec>{table}{group}</sec>"
    worker.check_chart(etree.fromstring(source))
    for altered in [source.replace(">A<", ">C<", 1), source.replace(">9<", ">8<", 1)]:
        with pytest.raises(ValueError, match="Stale chart"):
            worker.check_chart(etree.fromstring(altered))


def test_inline_bar_units_and_proportions_are_checked_per_table(worker):
    def check(*values):
        rows = "".join(
            f'<tr><tc><t>{i}</t></tc><tc><rect><pos treatAsChar="1"/>'
            f'<curSz width="{w}"/></rect><t>{value}</t></tc></tr>'
            for i, (w, value) in enumerate(values)
        )
        table = worker.etree.fromstring(f"<tbl>{rows}</tbl>".encode())
        worker.check_chart(table)

    check((113, "0일"), (31897, "7일"), (9113, "2일"), (22783, "5 일"))
    check((500, "1.5시간"), (1000, "3시간"))
    with pytest.raises(ValueError, match="Bar size mismatch"):
        check((1000, "7일"), (500, "2일"))
    with pytest.raises(ValueError, match="unit"):
        check((1000, "7일"), (500, "2시간"))
    with pytest.raises(ValueError, match="Missing bar value"):
        check((1000, "7일 뒤"))
    with pytest.raises(ValueError, match="Invalid bar"):
        check((114, "0일"), (31897, "7일"))


def test_numbered_step_captions_must_keep_their_square_and_text_when_mixed_with_bars(worker):
    source = (
        '<sec><tbl><tr><tc><rect><pos treatAsChar="1"/><curSz width="1814" height="1814"/>'
        '<fillBrush><winBrush faceColor="#1B1F4B"/></fillBrush>'
        "<drawText><t>1</t></drawText></rect><t/></tc><tc><t>관측</t></tc></tr></tbl>"
        '<tbl><tr><tc><t>A</t></tc><tc><rect><pos treatAsChar="1"/>'
        '<curSz width="1000" height="964"/><fillBrush><winBrush faceColor="#1B1F4B"/>'
        "</fillBrush></rect><t>85%</t></tc></tr></tbl></sec>"
    )
    worker.check_chart(worker.etree.fromstring(source.encode()))
    for altered in (
        source.replace('height="1814"', 'height="1400"'),
        source.replace("<t>1</t>", "<t>85%</t>"),
        source.replace("관측", "85%"),
        source.replace("85%", "누락"),
    ):
        with pytest.raises(ValueError, match="Unsupported step marker|Missing bar value"):
            worker.check_chart(worker.etree.fromstring(altered.encode()))
    with ZipFile("source.hwpx", "w") as archive:
        archive.writestr("Contents/section0.xml", source)
    geometry = worker.Counter(
        {("rect", "#1b1f4b", 1814, 1814): 1, ("rect", "#1b1f4b", 1000, 964): 1}
    )
    worker.compare_source(["1관측A85%"], [], geometry)
    with pytest.raises(ValueError, match="Figure mismatch"):
        worker.compare_source(["1관측A85%"], [], worker.Counter())
    with pytest.raises(ValueError, match="Lost text"):
        worker.compare_source(["관측A85%"], [], geometry)
