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
