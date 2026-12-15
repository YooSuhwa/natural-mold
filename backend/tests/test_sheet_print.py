import io

import pytest
from defusedxml import ElementTree
from xlsxwriter import Workbook

from app.services.artifacts import office_checks, printed_documents


def formatted_book():
    data = io.BytesIO()
    book = Workbook(data, {"constant_memory": True})
    sheet = book.add_worksheet("운행")
    sheet.set_column("A:A", 8)
    sheet.set_column("B:C", 16)
    sheet.write("A1", "65~80% 미만", book.add_format({"font_size": 9}))
    for ref, value, code in [
        ("B1", 46395, "yyyy-mm-dd"),
        ("C1", 722, '#,##0"명"'),
        ("A2", 0, "+0;-0;0"),
        ("B2", 64258000, '#,##0"원"'),
        ("C2", 0.752083333333, "0.0%"),
        ("A3", -2, "+0;-0;0"),
        ("B3", 4, '"A등급 "0"회"'),
        ("C3", 3, "+0;-0;0"),
    ]:
        sheet.write(ref, value, book.add_format({"num_format": code}))
    book.close()
    return data.getvalue()


def test_print_compares_displayed_sheet_values_and_preserves_numeric_and_text_checks():
    _, _, expected = printed_documents.prepare("xlsx", formatted_book(), {})
    text = "65~80%미만2027-01-08722명064,258,000원75.2%-2A등급4회+3"

    def compare(value):
        printed_documents.compare("xlsx", expected, [{"text": value, "images": [], "shapes": []}])

    compare(text)
    for old, new in [
        ("미만", "미"),
        ("75.2", "75.3"),
        ("08", "07"),
        ("722", "723"),
        ("-2", "2"),
        ("000원", "000"),
    ]:
        with pytest.raises(ValueError, match="Printed text"):
            compare(text.replace(old, new))


def test_print_copy_allows_room_for_unwrapped_korean_label_without_changing_data():
    raw = formatted_book()
    out, _, _ = printed_documents.prepare("xlsx", raw, {})
    before = office_checks.read_package(raw)
    after = office_checks.read_package(out)
    key = "xl/worksheets/sheet1.xml"
    assert [k for k in before if before[k] != after[k]] == [key]
    assert office_checks.sheet_values(before) == office_checks.sheet_values(after)
    first = ElementTree.fromstring(after[key]).find(".//{*}col")
    assert first is not None and float(first.attrib["width"]) >= 11
