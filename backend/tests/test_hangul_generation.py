import os
import uuid

import pytest

from app.config import settings
from app.services.artifacts import hangul
from tests.artifact_test_helpers import assert_application, seed_artifact_conversation

PATH = "/api/documents/generate-hwpx"


@pytest.mark.asyncio
@pytest.mark.skipif(not os.getenv("TEST_HANGUL_IMAGE"), reason="Requires HWPX build image")
async def test_generate_then_edit_one_cell(client, monkeypatch, tmp_path):
    monkeypatch.setattr(settings, "app_env", "dev")
    monkeypatch.setattr(settings, "document_editor_enabled", True)
    monkeypatch.setattr(settings, "document_hangul_image", os.environ["TEST_HANGUL_IMAGE"])
    monkeypatch.setattr(settings, "artifact_storage_dir", str(tmp_path / "objects"))
    cid, _ = await seed_artifact_conversation()
    body = {
        "title": "접수 대장",
        "target_conversation_id": str(cid),
        "request_id": str(uuid.uuid4()),
        "paragraphs": ["12월 18일"],
        "headers": ["담당자", "건수", "단가", "금액"],
        "rows": [
            ["김하늘", "120", "1000", "120000"],
            ["김하늘", "121", "1000", "121000"],
            ["합계", "241", "", "241000"],
        ],
    }
    response = await client.post(PATH, json=body)
    assert response.status_code == 201, response.text
    base = response.json()
    url = f"/api/artifacts/{base['artifact_id']}"
    first = (await client.get(url + "/download")).content
    assert_application(first)
    targets = await client.get(url + "/edit-fields", params={"version_id": base["version_id"]})
    assert targets.status_code == 200, targets.text
    fields = targets.json()["fields"]
    assert [i["value"] for i in fields][-4:] == body["rows"][-1]
    assert [i["index"] for i in fields if i["kind"] == "cell"] == list(range(16))
    assert len({i["index"] for i in fields}) == len(fields)
    req = {
        "request_id": str(uuid.uuid4()),
        "base_sha256": base["sha256"],
        "base_version_id": base["version_id"],
        "changes": [{"index": 8, "before": "김하늘", "after": "박지수"}],
    }
    change = req["changes"][0]
    for index in [7, 99]:
        assert (
            await client.post(
                url + "/field-proposals", json={**req, "changes": [{**change, "index": index}]}
            )
        ).status_code == 409
    res = await client.post(url + "/field-proposals", json=req)
    assert res.status_code == 202, res.text
    assert (await client.get(url + "/download")).content == first
    row = res.json()
    confirmation = {k: row[k] for k in ("base_version_id", "request_id", "digest")}
    endpoint = url + f"/proposals/{row['proposal_id']}/commit"
    alternate = os.getenv("TEST_PREVIOUS_HANGUL_IMAGE")
    if alternate and alternate != settings.document_hangul_image:
        with monkeypatch.context() as switched:
            switched.setattr(settings, "document_hangul_image", alternate)
            conflict = await client.post(endpoint, json=confirmation)
            assert conflict.status_code == 409 and "ENGINE_CHANGED" in conflict.text
            assert (await client.get(url + "/download")).content == first
    commit = await client.post(endpoint, json=confirmation)
    assert commit.status_code == 201, commit.text
    if alternate and alternate != settings.document_hangul_image:
        with monkeypatch.context() as switched:
            switched.setattr(settings, "document_hangul_image", alternate)
            retry = await client.post(endpoint, json=confirmation)
            assert retry.status_code == 200 and retry.json() == commit.json()
    after = (await client.get(url + "/download")).content
    assert_application(after)
    values = [f["value"] for f in hangul.fields(after)]
    assert values[4] == "김하늘" and values[8] == "박지수" and values[-2] == ""
    with pytest.raises(ValueError, match="Out of scope"):
        hangul.check_edit(first, after, [{**change, "index": 4}])


def test_preserve_date_and_reject_uneven_rows():
    from defusedxml import ElementTree
    from pydantic import ValidationError

    node = ElementTree.fromstring('<t xmlns="urn:test">12월<nbSpace/>18일</t>')
    assert hangul.content(node) == "12월 18일"
    with pytest.raises(ValidationError, match="열 수"):
        hangul.HangulRequest(
            title="검사",
            target_conversation_id=uuid.uuid4(),
            request_id=uuid.uuid4(),
            paragraphs=["제목"],
            headers=["건수", "단가"],
            rows=[["241"]],
        )


@pytest.mark.asyncio
async def test_unsupported_image_does_not_process_fields(monkeypatch):
    from app.services.artifacts import document_engine

    monkeypatch.setattr(settings, "document_editor_enabled", True)
    for bad in ("", "latest", "docker.example/demo:published"):
        monkeypatch.setattr(settings, "document_hangul_image", bad)
        assert not document_engine.enabled("hwpx")
    monkeypatch.setattr(settings, "document_hangul_image", "sha256:" + "b" * 64)
    monkeypatch.setattr(settings, "app_env", "production")
    assert not document_engine.enabled("hwpx")


def test_rich_header_keeps_other_cells_addressable(monkeypatch):
    from defusedxml import ElementTree

    root = ElementTree.fromstring("""
    <section xmlns="urn:test"><p><tbl rowCnt="2" colCnt="1">
      <tr><tc><cellAddr rowAddr="0" colAddr="0"/>
        <p><run><t>공개<lineBreak/>기준<tab/>안내</t></run></p></tc></tr>
      <tr><tc><cellAddr rowAddr="1" colAddr="0"/>
        <p><run><t>구술자 확인</t></run></p></tc></tr>
    </tbl></p></section>""")
    monkeypatch.setattr(hangul, "section", lambda _: (root, {}))
    fields = hangul.fields(b"", [{"paragraph": 0, "rows": 2, "columns": 1, "page": 3}])
    assert fields == [
        {
            "kind": "cell",
            "table": 1,
            "index": 1,
            "row": 2,
            "column": 1,
            "page": 3,
            "value": "구술자 확인",
        }
    ]
    with pytest.raises(ValueError, match="Incomplete table"):
        hangul.require_plain_grid(b"", 1, fields)


def test_address_single_paragraph_inside_a_layout_cell(monkeypatch):
    from defusedxml import ElementTree

    xml = (
        '<s xmlns="urn:test"><p><tbl rowCnt="1" colCnt="2"><tr>'
        '<tc><cellAddr rowAddr="0" colAddr="0"/><subList><p><run><t>Ⅱ</t></run></p></subList></tc>'
        '<tc><cellAddr rowAddr="0" colAddr="1"/><subList>'
        "<p><run><t>예약 인원과<nbSpace/>매출</t></run></p>"
        "<p><run><t>원래 설명</t></run></p>"
        "</subList></tc></tr></tbl></p></s>"
    )
    monkeypatch.setattr(hangul, "section", lambda data: (ElementTree.fromstring(data), {}))
    geometry = [{"paragraph": 0, "rows": 1, "columns": 2, "page": 3}]
    fields = hangul.fields(xml.encode(), geometry)
    assert fields[0]["index"] == 0
    assert [f["value"] for f in fields] == ["Ⅱ", "예약 인원과 매출", "원래 설명"]
    title = fields[1]
    assert title["page"] == 3
    assert title["cell_index"] == 1 and title["cell_paragraph"] == 0
    change = dict(title, before=title["value"], after="예약 실적")
    revised = xml.replace("예약 인원과<nbSpace/>매출", "예약 실적")
    hangul.check_edit(xml.encode(), revised.encode(), [change])
    with pytest.raises(ValueError, match="Out of scope"):
        hangul.check_edit(
            xml.encode(), revised.replace("원래 설명", "다른 설명").encode(), [change]
        )
    complex_cell = xml.replace("원래 설명", "다른<ctrl/>내용")
    assert all(f["value"] != "다른내용" for f in hangul.fields(complex_cell.encode(), geometry))


@pytest.mark.asyncio
@pytest.mark.skipif(not os.getenv("TEST_HANGUL_IMAGE"), reason="Requires HWPX build image")
async def test_real_worker_edits_two_runs_in_one_paragraph_and_preserves_the_badge(monkeypatch):
    import hashlib
    import io
    import zipfile

    from app.models.conversation_artifact import ConversationArtifact
    from app.services.artifacts import structured_edits as edits

    monkeypatch.setattr(settings, "app_env", "dev")
    monkeypatch.setattr(settings, "document_editor_enabled", True)
    monkeypatch.setattr(settings, "document_hangul_image", os.environ["TEST_HANGUL_IMAGE"])
    raw = await hangul.build_document(
        hangul.HangulRequest(
            request_id=uuid.uuid4(),
            target_conversation_id=uuid.uuid4(),
            title="운행 비교",
            paragraphs=["자료: 표 1"],
            headers=["지역", "예약"],
            rows=[["영월", "96"]],
        )
    )
    archive = io.BytesIO()
    with zipfile.ZipFile(io.BytesIO(raw)) as original, zipfile.ZipFile(archive, "w") as fixture:
        for entry in original.infolist():
            data = original.read(entry)
            if entry.filename == hangul.SECTION:
                data = data.replace(
                    "자료: 표 1</hp:t>".encode(),
                    (
                        '자료: 표 1</hp:t></hp:run><hp:run charPrIDRef="0"><hp:t>  모의  </hp:t>'
                        '</hp:run><hp:run charPrIDRef="0"><hp:t>   주: 많은 순.'
                        "<hp:nbSpace/>내부 기준 </hp:t>"
                    ).encode(),
                )
            fixture.writestr(entry, data)
    source = archive.getvalue()
    fields = await hangul.targets(source)
    changes = {"자료: 표 1": "자료: 표 2", "주: 많은 순. 내부 기준": "주: 적은 순. 내부 기준"}
    updates = [
        edits.FieldEdit(index=f["index"], before=f["value"], after=changes[f["value"]])
        for f in fields
        if f.get("run_index") is not None and f["value"] in changes
    ]
    assert len(updates) == 2
    body = edits.Request(
        request_id=uuid.uuid4(),
        base_version_id=uuid.uuid4(),
        base_sha256=hashlib.sha256(source).hexdigest(),
        changes=updates,
    )
    saved = await edits.apply(ConversationArtifact(extension="hwpx"), source, body)
    values = [f["value"] for f in await hangul.targets(saved) if "run_index" in f]
    assert values == ["자료: 표 2", "모의", "주: 적은 순. 내부 기준"]
