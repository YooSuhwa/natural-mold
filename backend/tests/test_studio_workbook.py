import uuid

import pytest
from defusedxml import ElementTree
from fastapi import HTTPException

from app.models.conversation_artifact import ConversationArtifact
from app.services.artifacts import (
    document_properties,
    office_checks,
    office_fields,
    structured_edits,
)
from app.services.document_studio import workbook
from app.services.document_studio.models import Analysis


@pytest.fixture
def spec():
    return Analysis.model_validate(
        {
            "kind": "xlsx",
            "studio": 1,
            "period": "30일 기준",
            "note": "계획 검토용 모의 데이터",
            "headers": ["거점", "방문(회)", "회당(원)", "매출(원)", "문의(건)", "체류(분)"],
            "rows": [
                ["서울", 120, 1000, 10, 20],
                ["대전", 85, 1000, 11, 30],
                ["부산", 36, 1000, 3, 15],
            ],
        }
    )


def request(field, after):
    return structured_edits.Request.model_validate(
        {
            "request_id": uuid.uuid4(),
            "base_version_id": uuid.uuid4(),
            "base_sha256": "1" * 64,
            "changes": [{"index": field["index"], "before": field["value"], "after": after}],
        }
    )


async def test_edits_preserve_inputs_update_chart_and_exclude_nonadditive_columns(spec):
    data = workbook.render("비교", spec)
    item = ConversationArtifact(extension="xlsx")
    targets = office_fields.fields(data, "xlsx")
    assert targets[0]["kind"] == "total"
    assert len(targets) == 13
    assert targets[1]["address"] == "B5"
    assert targets[1]["label"] == "서울 · 방문(회)"
    updated = await structured_edits.apply(item, data, request(targets[1], "130"))
    final = await structured_edits.apply(item, updated, request(targets[0], "on"))
    parts = office_checks.check_office(final, "xlsx")
    workbook.check(final, "비교", workbook.parse(parts)[1])
    assert ElementTree.fromstring(parts["docProps/app.xml"]).findtext("{*}Application") == "몰디"
    _, values, formulas = office_checks.sheet_values(parts)
    assert values["D5"] == "130000"
    assert values["B8"] == "251" and values["D8"] == "251000" and values["E8"] == "24"
    assert not values["C8"] and not values["F8"]
    assert formulas["D8"] == "SUM(D5:D7)"
    chart = ElementTree.fromstring(parts["xl/charts/chart1.xml"])
    assert [p.text for p in chart.findall(".//{*}numCache/{*}pt/{*}v")] == ["130", "85", "36"]
    with pytest.raises(HTTPException) as e:
        await structured_edits.apply(item, final, request(targets[1], "160"))
    assert e.value.status_code == 409
    with pytest.raises(HTTPException) as e:
        await structured_edits.apply(item, data, request(targets[0], "invalid"))
    assert e.value.status_code == 422


def test_no_false_pass_on_stale_or_foreign_data(spec):
    data = workbook.render("비교", spec)
    parts = office_checks.check_office(data, "xlsx")
    for path, old, new in (
        (workbook.SHEET_PATH, b"<v>120000</v>", b"<v>130000</v>"),
        ("xl/charts/chart1.xml", b"<c:v>120</c:v>", b"<c:v>130</c:v>"),
        ("xl/styles.xml", b"Pretendard", b"OtherFont"),
    ):
        assert old in parts[path]
        broken = document_properties.replace_parts(data, {path: parts[path].replace(old, new)})
        with pytest.raises(ValueError, match="Stale|changed"):
            workbook.check(broken, "비교", spec)


def test_studio_strings_never_create_hyperlinks_or_execute(spec):
    spec = spec.model_copy(update={"note": "https://example.com", "period": "=A1"})
    data = workbook.render("분석", spec)
    workbook.check(data, "분석", spec)
    parts = office_checks.check_office(data, "xlsx")
    _, values, formula = office_checks.sheet_values(parts)
    assert "A1" not in formula and values["A1"] == "=A1"
    assert b"hyperlink" not in parts[workbook.SHEET_PATH]


def test_print_checks_follow_the_dashboard_and_include_thousands_separators(spec):
    from app.services.artifacts import printed_documents

    spec = spec.model_copy(update={"total": True})
    data = workbook.render("지역 비교", spec)
    _, _, pages = printed_documents.prepare("xlsx", data, {})
    (page,) = pages
    assert page.bars and page.bars.labels == ["서울", "대전", "부산"]
    assert page.bars.values == [[120], [85], [36]]
    assert "합계241241,00024" in page.text
    assert page.bars.title == "방문(회)"
