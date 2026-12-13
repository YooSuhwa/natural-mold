import io
import os
import uuid
from zipfile import ZipFile

import pytest
from fastapi import HTTPException

from app.config import settings
from app.services.artifacts import document_engine, office_checks
from tests.artifact_test_helpers import seed_artifact_conversation

PATH = "/api/documents/generate-office"
SPECS = [
    {"kind": "docx", "paragraphs": ["서울 120건", "확인일 12월 18일"]},
    {
        "kind": "pptx",
        "slides": [
            {"title": "서울", "lines": ["120건", "12월 18일"]},
            {"title": "대전", "lines": ["85건"]},
            {"title": "부산", "lines": ["36건"]},
        ],
    },
    {
        "kind": "xlsx",
        "sheet": "출고",
        "rows": [
            ["지역", "출고", "단가", "매출"],
            ["서울", 120, 1000, {"formula": "B2*C2"}],
            ["대전", 85, 1000, {"formula": "B3*C3"}],
            ["부산", 36, 1000, {"formula": "B4*C4"}],
            ["합계", {"formula": "SUM(B2:B4)"}, None, {"formula": "SUM(D2:D4)"}],
        ],
    },
]


def book(chart="130", total="251", second="900"):
    data = io.BytesIO()
    with ZipFile(data, "w") as z:
        z.writestr("[Content_Types].xml", "<Types/>")
        z.writestr("xl/workbook.xml", '<workbook><sheet name="Sheet"/></workbook>')
        z.writestr(
            "xl/worksheets/sheet1.xml",
            f'<rows><c r="B2"><v>130</v></c><c r="B3"><v>121</v></c>'
            f'<c r="C3"><v>900</v></c><c r="B4"><f>SUM(B2:B3)</f><v>{total}</v></c></rows>',
        )
        series = "".join(
            f"<ser><val><numRef><f>Sheet!${col}${row}:${col}${row}</f>"
            f'<numCache><pt idx="0"><v>{v}</v></pt></numCache></numRef></val></ser>'
            for col, row, v in [("B", 2, chart), ("C", 3, second)]
        )
        z.writestr("xl/charts/chart1.xml", f"<chart>{series}</chart>")
    return data.getvalue()


@pytest.mark.parametrize(
    "bad", [{"chart": "120"}, {"second": "1000"}, {"total": "241"}, {"total": ""}]
)
def test_independent_chart_and_formula_gate(bad):
    office_checks.check_office(book(), "xlsx")
    with pytest.raises(ValueError, match="Stale|Invalid Office"):
        office_checks.check_office(book(**bad), "xlsx")


@pytest.fixture
async def request_body(monkeypatch, tmp_path):
    monkeypatch.setattr(settings, "document_editor_enabled", True)
    monkeypatch.setattr(settings, "artifact_storage_dir", str(tmp_path / "objects"))
    cid, _ = await seed_artifact_conversation()
    return {
        "target_conversation_id": str(cid),
        "request_id": str(uuid.uuid4()),
        "title": "출고 실적",
        "document": SPECS[0],
    }


@pytest.mark.asyncio
async def test_block_bad_outputs(client, request_body, monkeypatch):
    calls = []

    async def invalid(*args):
        calls.append(args)
        return book()

    monkeypatch.setattr(document_engine, "run", invalid)
    assert (
        await client.post(PATH, json={**request_body, "target_conversation_id": str(uuid.uuid4())})
    ).status_code == 404
    assert (
        await client.post(PATH, json={**request_body, "document": {**SPECS[2], "rows": [["=1+1"]]}})
    ).status_code == 422
    assert not calls
    assert (await client.post(PATH, json=request_body)).status_code == 422
    assert len(calls) == 1
    monkeypatch.setattr(settings, "document_editor_enabled", False)
    assert (await client.post(PATH, json=request_body)).status_code == 503


@pytest.mark.skipif(
    not os.getenv("TEST_DOCUMENT_ENGINE_IMAGE"), reason="Requires isolated GenOffice image"
)
@pytest.mark.parametrize("spec", SPECS)
@pytest.mark.asyncio
async def test_real_generation(client, request_body, monkeypatch, spec):
    monkeypatch.setattr(settings, "app_env", "dev")
    monkeypatch.setattr(settings, "document_engine_image", os.environ["TEST_DOCUMENT_ENGINE_IMAGE"])
    body = {**request_body, "document": spec}
    response = await client.post(PATH, json=body)
    assert response.status_code == 201, response.text
    result = response.json()
    data = (await client.get(f"/api/artifacts/{result['artifact_id']}/download")).content
    office_checks.check_office(data, spec["kind"])
    assert result["version_number"] == 1
    repeat = await client.post(PATH, json=body)
    assert repeat.status_code == 200 and repeat.json() == result
    assert (await client.post(PATH, json={**body, "title": "다른 문서"})).status_code == 409
    if spec["kind"] == "docx":
        with pytest.raises(HTTPException, match="DOCUMENT_RENDERER_UNAVAILABLE"):
            await document_engine.run("convert", "docx", "pdf", data)


@pytest.mark.skipif(
    not os.getenv("TEST_DOCUMENT_ENGINE_IMAGE"), reason="Requires isolated GenOffice image"
)
@pytest.mark.parametrize(
    ("spec", "original", "replacement"),
    [
        (SPECS[0], "확인일 12월 18일", "확인일 12월 21일"),
        (SPECS[1], "12월 18일", "12월 21일"),
        (SPECS[2], "120", "130"),
    ],
)
@pytest.mark.asyncio
async def test_real_structured_edit(client, request_body, monkeypatch, spec, original, replacement):
    monkeypatch.setattr(settings, "app_env", "dev")
    monkeypatch.setattr(settings, "document_engine_image", os.environ["TEST_DOCUMENT_ENGINE_IMAGE"])
    result = (await client.post(PATH, json={**request_body, "document": spec})).json()
    url = f"/api/artifacts/{result['artifact_id']}"
    response = await client.get(url + "/edit-fields", params={"version_id": result["version_id"]})
    assert response.status_code == 200, response.text
    slot = next(f for f in response.json()["fields"] if f["value"] == original)
    req = {
        "request_id": str(uuid.uuid4()),
        "base_sha256": result["sha256"],
        "base_version_id": result["version_id"],
        "changes": [{"index": slot["index"], "before": original, "after": replacement}],
    }
    proposed = await client.post(url + "/field-proposals", json=req)
    assert proposed.status_code == 202, proposed.text
    row = proposed.json()
    confirmation = {k: row[k] for k in ("base_version_id", "request_id", "digest")}
    endpoint = url + f"/proposals/{row['proposal_id']}/commit"
    alternate = os.getenv("TEST_PREVIOUS_OFFICE_IMAGE")
    if alternate and alternate != settings.document_engine_image:
        original_bytes = (await client.get(url + "/download")).content
        with monkeypatch.context() as switched:
            switched.setattr(settings, "document_engine_image", alternate)
            conflict = await client.post(endpoint, json=confirmation)
            assert conflict.status_code == 409 and "ENGINE_CHANGED" in conflict.text
            assert (await client.get(url + "/download")).content == original_bytes
            replay = await client.post(PATH, json={**request_body, "document": spec})
            assert replay.status_code == 200 and replay.json() == result
    commit = await client.post(endpoint, json=confirmation)
    assert commit.status_code == 201, commit.text
    assert commit.json()["version_number"] == 2
    if alternate and alternate != settings.document_engine_image:
        with monkeypatch.context() as switched:
            switched.setattr(settings, "document_engine_image", alternate)
            retry = await client.post(endpoint, json=confirmation)
            assert retry.status_code == 200 and retry.json() == commit.json()
    fresh = await client.get(
        url + "/edit-fields", params={"version_id": commit.json()["version_id"]}
    )
    assert fresh.json()["fields"] == [
        {**f, "value": replacement} if f == slot else f for f in response.json()["fields"]
    ]
    if spec["kind"] == "xlsx":
        data = (await client.get(url + "/download")).content
        _, numbers, _ = office_checks.sheet_values(office_checks.check_office(data, "xlsx"))
        assert (numbers["B5"], numbers["D5"]) == ("251", "251000")


@pytest.mark.skipif(
    not os.getenv("TEST_DOCUMENT_ENGINE_IMAGE"), reason="Requires isolated GenOffice image"
)
@pytest.mark.asyncio
async def test_engine_interruption_and_retry_publish_only_one_first_version(
    client, request_body, monkeypatch
):
    import asyncio
    from unittest.mock import AsyncMock

    monkeypatch.setattr(settings, "app_env", "dev")
    monkeypatch.setattr(settings, "document_engine_image", os.environ["TEST_DOCUMENT_ENGINE_IMAGE"])
    with monkeypatch.context() as unavailable:
        unavailable.setattr(
            asyncio, "create_subprocess_exec", AsyncMock(side_effect=OSError("worker unavailable"))
        )
        interrupted = await client.post(PATH, json=request_body)
    assert interrupted.status_code == 503
    original = asyncio.create_subprocess_exec

    async def change_after_exit(*args, **kwargs):
        process = await original(*args, **kwargs)
        wait = process.wait

        async def replaced():
            code = await wait()
            monkeypatch.setattr(settings, "document_engine_image", "sha256:" + "c" * 64)
            return code

        monkeypatch.setattr(process, "wait", replaced)
        return process

    with monkeypatch.context() as swapped:
        swapped.setattr(asyncio, "create_subprocess_exec", change_after_exit)
        failed = await client.post(PATH, json=request_body)
    assert failed.status_code == 503
    assert "DOCUMENT_ENGINE_CHANGED" in failed.text
    monkeypatch.setattr(settings, "document_engine_image", os.environ["TEST_DOCUMENT_ENGINE_IMAGE"])
    retry = await client.post(PATH, json=request_body)
    assert retry.status_code == 201 and retry.json()["version_number"] == 1
    replay = await client.post(PATH, json=request_body)
    assert replay.status_code == 200 and replay.json() == retry.json()
