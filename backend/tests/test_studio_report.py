import os
import uuid
from io import BytesIO
from xml.etree.ElementTree import tostring

import pytest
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
    dataset.total = False
    with pytest.raises(ValueError, match="갱신"):
        report.read(changed, dataset, draft.workbook)
    output = await document_engine.run("convert", "hwpx", "pdf", changed)
    assert output.startswith(b"%PDF-")
