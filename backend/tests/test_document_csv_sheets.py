import io
from zipfile import ZipFile

import pytest

from app.services.artifacts import conversions


def workbook(value="00123", state="visible", target="worksheets/sheet7.xml"):
    out = io.BytesIO()
    with ZipFile(out, "w") as z:
        z.writestr("[Content_Types].xml", "<Types/>")
        z.writestr(
            "xl/workbook.xml",
            '<workbook xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships">'
            '<sheets><sheet name="첫 장" r:id="rId8"/>'
            f'<sheet name="발주" r:id="rId1" state="{state}"/></sheets></workbook>',
        )
        root = "http://schemas.openxmlformats.org/officeDocument/2006/relationships/"
        z.writestr(
            "xl/_rels/workbook.xml.rels",
            f'<Relationships><Relationship Type="{root}worksheet" Id="rId8" '
            'Target="/xl/worksheets/sheet1.xml"/>'
            f'<Relationship Type="{root}worksheet" Id="rId1" Target="{target}"/>'
            f'<Relationship Type="{root}sharedStrings" Id="rId2" '
            'Target="sharedStrings.xml"/></Relationships>',
        )
        z.writestr("xl/sharedStrings.xml", f"<sst><si><t>{value}</t></si></sst>")
        z.writestr(
            "xl/worksheets/sheet1.xml",
            '<worksheet><sheetData><row><c r="A1"><v>42</v></c></row></sheetData></worksheet>',
        )
        z.writestr(
            "xl/worksheets/sheet7.xml",
            '<worksheet><sheetData><row><c r="A1" t="s"><v>0</v></c>'
            '<c r="B1"><v>120</v></c></row></sheetData></worksheet>',
        )
    return out.getvalue()


def test_explicit_sheet_uses_the_relationship_and_keeps_text_codes():
    data = workbook()
    assert conversions.export_csv(data, "발주").decode("utf-8-sig") == "00123,120\r\n"
    assert conversions.export_csv(data, "첫 장").decode("utf-8-sig") == "42\r\n"
    with pytest.raises(ValueError, match="Select one sheet"):
        conversions.export_csv(data)


@pytest.mark.parametrize(
    ("name", "changes"),
    [
        ("없음", {}),
        ("발주", {"state": "hidden"}),
        ("발주", {"state": "veryHidden"}),
        ("발주", {"target": "worksheets/sheet1.xml"}),
        ("발주", {"value": "=9+1"}),
    ],
)
def test_refuse_invalid_worksheet(name, changes):
    with pytest.raises(
        ValueError, match="Unknown sheet|Hidden sheet|Ambiguous worksheet|Unsafe CSV"
    ):
        conversions.export_csv(workbook(**changes), name)


def test_default_sheet_keeps_the_previous_request_digest():
    import uuid

    request = conversions.Conversion(
        request_id=uuid.uuid4(),
        target_conversation_id=uuid.uuid4(),
        source="attachment",
        source_id=uuid.uuid4(),
        source_sha256="a" * 64,
        target_format="csv",
        accept_layout_changes=True,
    )
    assert "sheet_name" not in request.model_dump_json()
    assert (
        request.model_dump_json()
        != request.model_copy(update={"sheet_name": "발주"}).model_dump_json()
    )


def test_selected_sheet_is_visible_in_the_review_filename():
    from fastapi import HTTPException

    assert conversions.result_name("주문.xlsx", "csv", "발주") == "주문 - 발주.csv"
    assert conversions.result_name("주문.xlsx", "csv") == "주문.csv"
    with pytest.raises(HTTPException, match="INVALID_FILENAME"):
        conversions.result_name("주문.xlsx", "csv", "../hidden")
