import os
import uuid
from io import BytesIO
from xml.etree.ElementTree import tostring

import pytest
from fastapi import HTTPException
from PIL import Image

from app.config import settings
from app.models.conversation_artifact import ConversationArtifact
from app.services.artifacts import document_engine, hangul, structured_edits
from app.services.document_studio import photos, report
from app.services.document_studio.models import Analysis, Report


@pytest.fixture
def dataset():
    return Analysis.model_validate(
        {
            "kind": "xlsx",
            "studio": 1,
            "period": "2026년 3월",
            "note": "교육용 모의 자료",
            "headers": ["지역", "방문(회)", "시간(분)", "누적(분)", "문의(건)", "면적(㎡)"],
            "rows": [["서울", 120, 20, 10, 20], ["대전", 85, 40, 11, 30], ["부산", 36, 30, 3, 15]],
            "total": True,
        }
    )


@pytest.fixture
def draft():
    return Report.model_validate(
        {
            "studio": 1,
            "kind": "hwpx",
            "workbook": "방문 현황.xlsx",
            "image": "라운지.png",
            "headline": "방문 기록으로 본 세 지역",
            "summary": "대전 지점의 운영 시간을 검토합니다.",
            "evidence": [
                {"source": "지역 조사", "finding": "실측이 필요합니다."},
                {"source": "내부 검토", "finding": "운영 시간을 조정합니다."},
            ],
            "focus": "대전",
            "insight": "대전은 누적 시간이 깁니다.",
            "steps": [
                {"period": "1주", "action": "준비", "check": "지역 조사"},
                {
                    "period": "2주",
                    "action": "운영",
                    "check": "방문자 조사",
                    "detail": "방문 현황을 기록합니다.",
                },
                {"period": "3주", "action": "검토", "check": "방문자 조사"},
            ],
            "decision": "서울과 비교한 뒤 결정합니다.",
        }
    )


def photo():
    buf = BytesIO()
    Image.new("RGB", (300, 200), "green").save(buf, "PNG")
    return photos.prepare(buf.getvalue(), "report")


def edit(field, after):
    return structured_edits.Request.model_validate(
        {
            "request_id": uuid.uuid4(),
            "base_version_id": uuid.uuid4(),
            "base_sha256": "1" * 64,
            "changes": [{"index": field["index"], "before": field["value"], "after": after}],
        }
    )


def test_only_selectable_photo_and_matching_analysis(dataset, draft):
    with pytest.raises(ValueError, match="Cannot read"):
        photos.prepare(b"<svg/>", "report")
    draft.focus = "창원"
    with pytest.raises(ValueError, match="분석표"):
        report.blocks("운영 계획", draft, dataset)


@pytest.mark.skipif(
    not os.environ.get("TEST_HANGUL_IMAGE"), reason="Needs the pinned Hangul worker"
)
async def test_roundtrip_page_scoped_edits_then_print(dataset, draft, monkeypatch):
    monkeypatch.setattr(settings, "app_env", "dev")
    monkeypatch.setattr(settings, "document_hangul_image", os.environ["TEST_HANGUL_IMAGE"])
    monkeypatch.setattr(settings, "document_editor_enabled", True)
    monkeypatch.setattr(settings, "artifact_revisions", True)
    item = ConversationArtifact(extension="hwpx")
    source = await report.build("운영 계획", draft, dataset, photo())
    fields = await hangul.targets(source)
    (align,) = [f for f in fields if f["kind"] == "alignment"]
    assert align["page"] == 3 and align["table"] == 2
    assert "CENTER" in align["options"]
    matches = [f for f in fields if f["value"] == "방문자 조사"]
    assert len(matches) == 2 and matches[1]["page"] == 3
    before, _ = hangul.section(source)
    centered = await structured_edits.apply(item, source, edit(align, "CENTER"))
    changed = await structured_edits.apply(item, centered, edit(matches[1], "재방문율"))
    after, _ = hangul.section(changed)
    assert tostring(before.findall(".//{*}tbl")[0]) == tostring(after.findall(".//{*}tbl")[0])
    updated = await hangul.targets(changed)
    assert next(f for f in updated if f["kind"] == "alignment")["value"] == "CENTER"
    actual = report.read(changed, dataset, draft.workbook)
    assert actual.steps[1].check == "방문자 조사"
    assert actual.steps[2].check == "재방문율"
    prose = [f for f in updated if f["kind"] == "paragraph"]
    assert [(f["role"], f["page"]) for f in prose] == [
        ("headline", 1),
        ("summary", 1),
        ("insight", 2),
        ("decision", 3),
    ]
    assert len({f["index"] for f in updated}) == len(updated)
    assert prose[1]["value"] == draft.summary
    assert all(f["kind"] != "paragraph" for f in hangul.fields(changed))
    wording = "30일 모의 운영에서 한 사람이 평균 34분을 머물렀습니다."
    revised = await structured_edits.apply(item, changed, edit(prose[1], wording))
    assert report.read(revised, dataset, draft.workbook) == actual.model_copy(
        update={"summary": wording}
    )
    revised_root, revised_parts = hangul.section(revised)
    for previous, current in zip(
        after.findall(".//{*}tbl"), revised_root.findall(".//{*}tbl"), strict=True
    ):
        assert tostring(previous) == tostring(current)
    assert revised_parts == hangul.section(changed)[1]
    for bad in (" ", "가" * 87):
        with pytest.raises(HTTPException) as err:
            await structured_edits.apply(item, changed, edit(prose[1], bad))
        assert err.value.status_code == 422
    with pytest.raises(HTTPException) as err:
        await structured_edits.apply(item, revised, edit(prose[1], "변경"))
    assert err.value.status_code == 409
    dataset.total = False
    with pytest.raises(ValueError, match="갱신"):
        report.read(changed, dataset, draft.workbook)
    output = await document_engine.run("convert", "hwpx", "pdf", changed)
    assert output.startswith(b"%PDF-")


@pytest.fixture
def outline(draft):
    from app.services.document_studio.models import Deck

    return Deck(
        studio=1,
        kind="pptx",
        workbook=draft.workbook,
        report="운영 계획.hwpx",
        titles=(
            "세 지역 방문 기록",
            "근거 자료를 확인합니다",
            "대전은 왜 다를까요",
            "우리 지점의 방문 횟수",
            "세 단계로 준비합니다",
            "다음 달에 시작합니다",
        ),
    )


def test_editable_deck_checks_native_objects_and_evidence(dataset, draft, outline):
    import hashlib

    from app.services.artifacts import office_fields
    from app.services.document_studio import deck

    outline.image = "라운지.png"
    images = {"cover": photo()}
    hashes = {"cover": hashlib.sha256(images["cover"]).hexdigest()}
    raw = deck.render("세 지점 이야기", outline, draft, dataset, images)
    deck.check(raw, outline, draft, dataset, hashes)
    with pytest.raises(ValueError, match="photo"):
        deck.check(raw, outline, draft, dataset, {"cover": "other"})
    fields = office_fields.fields(raw, "pptx")
    assert [(t["slide"], t["value"]) for t in fields if t.get("role") == "title"] == list(
        enumerate(outline.titles[1:5], 2)
    )
    cell = next(f for f in fields if f["slide"] == 4 and f["value"] == "120")
    changed = office_fields.replace_runs(raw, "pptx", [{**cell, "before": "120", "after": "130"}])
    with pytest.raises(ValueError, match="table mismatch"):
        deck.check(changed, outline, draft, dataset, hashes)
    draft.steps[-1].check = "월별 실적"
    with pytest.raises(ValueError, match="sources"):
        deck.check(raw, outline, draft, dataset, hashes)


def test_studio_chart_validates_printed_labels_and_individual_columns(dataset, draft, outline):
    from app.services.artifacts import printed_documents
    from app.services.document_studio import deck

    raw = deck.render("세 지점 이야기", outline, draft, dataset, {})
    chart = printed_documents.prepare("pptx", raw, {})[2][2].bars
    assert chart and chart.visible_numbers and not chart.legend
    boxes: list[list[float]] = [[0, 0, 10, 120], [12, 0, 22, 85], [24, 0, 34, 36]]
    caption = "050100150서울대전부산1208536"
    chart.check(caption, boxes)
    with pytest.raises(ValueError, match="labels"):
        chart.check(caption + "지역", boxes)
    with pytest.raises(ValueError, match="heights"):
        chart.check(caption, [boxes[0], boxes[1], [24, 0, 34, 39]])


@pytest.mark.skipif(not os.environ.get("TEST_DOCUMENT_ENGINE_IMAGE"), reason="Needs GenOffice")
async def test_reopen_and_change_slide_titles_only(monkeypatch, dataset, draft, outline):
    from app.services.artifacts import office_checks, office_fields
    from app.services.document_studio import deck

    monkeypatch.setattr(settings, "app_env", "dev")
    monkeypatch.setattr(settings, "document_engine_image", os.environ["TEST_DOCUMENT_ENGINE_IMAGE"])
    monkeypatch.setattr(settings, "document_editor_enabled", True)
    monkeypatch.setattr(settings, "artifact_revisions", True)
    raw = await deck.build("세 지점 이야기", outline, draft, dataset, {})
    item = ConversationArtifact(extension="pptx")
    for slide, title in [(3, "대전의 특징"), (4, "방문 횟수 비교")]:
        fields = office_fields.fields(raw, "pptx")
        (field,) = [f for f in fields if f["slide"] == slide and f.get("role") == "title"]
        edited = await structured_edits.apply(item, raw, edit(field, title))
        prev = office_checks.read_package(raw)
        now = office_checks.read_package(edited)
        assert now.keys() == prev.keys()
        assert [name for name, data in now.items() if prev[name] != data] == [
            f"ppt/slides/slide{slide}.xml"
        ]
        assert office_fields.fields(edited, "pptx")[field["index"]]["value"] == title
        raw = edited


@pytest.mark.skipif(
    not all(os.environ.get(k) for k in ("TEST_DOCUMENT_PRINT_IMAGE", "TEST_HANGUL_IMAGE")),
    reason="Needs pinned print and PDF workers",
)
async def test_print_keeps_both_photos_and_native_chart(monkeypatch, dataset, draft, outline):
    from app.services.artifacts import printed_documents
    from app.services.document_studio import deck

    monkeypatch.setattr(settings, "app_env", "dev")
    monkeypatch.setattr(settings, "document_editor_enabled", True)
    monkeypatch.setattr(settings, "artifact_revisions", True)
    monkeypatch.setattr(settings, "document_hangul_image", os.environ["TEST_HANGUL_IMAGE"])
    monkeypatch.setattr(settings, "document_print_image", os.environ["TEST_DOCUMENT_PRINT_IMAGE"])
    images = {}
    for key, shade in [("cover", "orange"), ("detail", "teal")]:
        buf = BytesIO()
        Image.new("RGB", (1200, 960), shade).save(buf, "JPEG")
        images[key] = photos.prepare(buf.getvalue(), "cover" if key == "cover" else "detail")
    outline.image = "매장.jpg"
    outline.detail_image = "손님.jpg"
    raw = deck.render("세 지점 이야기", outline, draft, dataset, images)
    pdf = await printed_documents.export("pptx", raw, {})
    assert pdf.startswith(b"%PDF-")


@pytest.mark.skipif(not os.environ.get("TEST_HANGUL_IMAGE"), reason="Needs Hangul worker")
async def test_policy_brief_sort_only_page_three_then_reuse_page_nine(dataset, draft, monkeypatch):
    from app.services.artifacts import document_order
    from app.services.document_studio.models import Topic

    monkeypatch.setattr(settings, "app_env", "dev")
    monkeypatch.setattr(settings, "document_hangul_image", os.environ["TEST_HANGUL_IMAGE"])
    monkeypatch.setattr(settings, "document_editor_enabled", True)
    monkeypatch.setattr(settings, "artifact_revisions", True)
    item = ConversationArtifact(extension="hwpx")
    topic = Topic(
        title="관람 운영",
        lead="해설 시간을 확인합니다.",
        points=(
            ("준비", "동선을 확인합니다."),
            ("기록", "인원을 기록합니다."),
            ("결과", "재방문을 집계합니다."),
        ),
        recommendation="예외 기록을 확인합니다.",
    )
    draft.topics = (topic, topic, topic, topic)
    source = await report.build("운영 계획", draft, dataset, photo())
    order = document_order.Sort(page=3, table=2, column="방문(회)", order="ascending")
    result = await structured_edits.apply_order(item, source, order)
    before, after = [hangul.section(file)[0].findall(".//{*}tbl") for file in (source, result)]
    assert all(
        tostring(x) == tostring(y)
        for i, (x, y) in enumerate(zip(before, after, strict=True))
        if i != 1
    )
    assert [r[0] for r in report.table_rows(after[1])] == ["지역", "부산", "대전", "서울", "합계"]
    targets = await hangul.targets(result)
    field = next(
        f for f in targets if f.get("page") == 9 and f.get("row") == 3 and f["column"] == 3
    )
    changed = await structured_edits.apply(item, result, edit(field, "회수율"))
    assert report.read(changed, dataset, draft.workbook).steps[1].check == "회수율"
