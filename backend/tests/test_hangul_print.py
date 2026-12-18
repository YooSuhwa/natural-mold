import json
from importlib import import_module
from pathlib import Path
from zipfile import ZipFile

import pypdfium2 as pdf
import pytest
import reportlab


def test_search_layer_requires_visible_text_and_matching_source(monkeypatch, tmp_path):
    directory = Path(__file__).resolve().parents[2] / "scripts/document-engines/hangul"
    monkeypatch.syspath_prepend(str(directory))
    hangul_pdf = import_module("hangul_pdf")

    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(hangul_pdf, "FONT", Path(reportlab.__file__).parent / "fonts/Vera.ttf")
    with ZipFile("source.hwpx", "w") as archive:
        archive.writestr("Contents/section0.xml", "<sec><p><t>Budget 241</t></p></sec>")
    run = {"text": "Budget 241", "x": 15, "y": 19, "w": 70, "h": 14, "fontSize": 14}
    markup = (
        '<svg xmlns="http://www.w3.org/2000/svg" width="300" height="450">'
        '<text x="15" y="31" font-size="14">Budget 241</text></svg>'
    )
    Path("0.svg").write_text(markup)
    Path("0.json").write_text(json.dumps({"runs": [run]}))
    data = hangul_pdf.make_pdf()
    doc = pdf.PdfDocument(data)
    assert len(doc) == 1 and doc[0].get_textpage().get_text_bounded() == "Budget 241"
    Path("0.json").write_text(json.dumps({"runs": [{**run, "text": "Budget 120"}]}))
    with pytest.raises(ValueError, match="glyph or layout"):
        hangul_pdf.make_pdf()
    Path("0.svg").write_text(markup.replace("241", "120"))
    with pytest.raises(ValueError, match="Lost text"):
        hangul_pdf.make_pdf()
    Path("0.svg").write_text(
        markup.replace("</svg>", '<image href="https://example.invalid/figure.png"/></svg>')
    )
    with pytest.raises(ValueError, match="External picture"):
        hangul_pdf.make_pdf()


def test_report_headings_and_text_use_pinned_sans_faces(monkeypatch, tmp_path):
    directory = Path(__file__).resolve().parents[2] / "scripts/document-engines/hangul"
    monkeypatch.syspath_prepend(str(directory))
    worker = import_module("hangul_pdf")
    monkeypatch.chdir(tmp_path)
    font = worker.TTFont("test", str(Path(reportlab.__file__).parent / "fonts/Vera.ttf"))
    Path("0.svg").write_text(
        '<svg xmlns="http://www.w3.org/2000/svg" width="300" height="450">'
        '<text x="15" y="31" font-family="Pretendard,serif" font-weight="bold">Study</text></svg>'
    )
    Path("0.json").write_text(json.dumps({"runs": [{"text": "Study"}]}))

    def inspect_fonts(**options):
        assert 'font-family="NanumGothic"' in options["svg_string"]
        assert 'font-weight="bold"' in options["svg_string"]
        assert options["skip_system_fonts"]
        assert {"NanumGothic.ttf", "NanumGothicBold.ttf"} <= {
            Path(filename).name for filename in options["font_files"]
        }
        raise RuntimeError("inspected")

    monkeypatch.setattr(worker.resvg_py, "svg_to_bytes", inspect_fonts)
    with pytest.raises(RuntimeError, match="inspected"):
        worker.render(0, font, [])


def test_repeated_headers_and_inline_bars_must_match_source(monkeypatch, tmp_path):
    directory = Path(__file__).resolve().parents[2] / "scripts/document-engines/hangul"
    monkeypatch.syspath_prepend(str(directory))
    worker = import_module("hangul_pdf")
    monkeypatch.chdir(tmp_path)

    def write_report(width):
        rows = "".join(
            f'<tr><tc><rect><pos treatAsChar="1"/><curSz width="{w}"/></rect>'
            f"<t>{value}%</t></tc></tr>"
            for w, value in [(1000, 80), (width, 40)]
        )
        with ZipFile("source.hwpx", "w") as archive:
            archive.writestr(
                "Contents/section0.xml",
                '<sec><t>Cover</t><header applyPageType="BOTH"><t>Title</t></header>'
                f"<tbl><caption><t>Rate</t></caption>{rows}</tbl></sec>",
            )

    pages = ["Cover", "Title80%40%Rate"]
    write_report(500)
    worker.compare_source(pages, [])
    worker.compare_source(["TitleCover", "Title80%40%Rate"], [])
    for first in ["Title", "TitleTitleCover", "WrongCover", "CoverTitle"]:
        with pytest.raises(ValueError, match="Lost text"):
            worker.compare_source([first, "Title80%40%Rate"], [])
    with pytest.raises(ValueError, match="Missing repeated header"):
        worker.compare_source(["Cover", "Other80%40%Rate"], [])
    with pytest.raises(ValueError, match="Lost text"):
        worker.compare_source(["Cover", "Title40%80%Rate"], [])
    write_report(740)
    with pytest.raises(ValueError, match="Bar size mismatch"):
        worker.compare_source(pages, [])
