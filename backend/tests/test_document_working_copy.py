import hashlib
import uuid

import pytest

from app.config import settings
from app.models.message_attachment import MessageAttachment
from tests.artifact_test_helpers import seed_artifact_conversation
from tests.conftest import TestSession

PATH = "/api/documents/working-copies"
CONTENT = b"\xef\xbb\xbf# header\r\n" + ("보존 🤝\r\n" * 90000).encode()


@pytest.fixture
async def attachment(client, tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "document_editor_enabled", True)
    monkeypatch.setattr(settings, "upload_dir", str(tmp_path / "uploads"))
    monkeypatch.setattr(settings, "artifact_storage_dir", str(tmp_path / "objects"))
    cid, _ = await seed_artifact_conversation()
    upload = await client.post(
        "/api/uploads", files={"file": ("note.md", CONTENT, "text/markdown")}
    )
    assert upload.status_code == 201
    return {
        "source_attachment_id": upload.json()["id"],
        "expected_sha256": hashlib.sha256(CONTENT).hexdigest(),
        "target_conversation_id": str(cid),
        "request_id": str(uuid.uuid4()),
        "intent": "resume",
    }


@pytest.mark.asyncio
async def test_working_copy_replay_and_explicit_new(client, attachment):
    a = await client.post(PATH, json=attachment)
    assert a.status_code == 201, a.text
    assert a.json()["version_number"] == 1
    assert a.json()["sha256"] == attachment["expected_sha256"]
    for key in (attachment["request_id"], str(uuid.uuid4())):
        r = await client.post(PATH, json={**attachment, "request_id": key})
        assert r.status_code == 200
        assert r.json() == a.json()
    conflict = await client.post(PATH, json={**attachment, "intent": "new"})
    assert conflict.status_code == 409
    for body in (
        {"intent": "new"},
        {"target_conversation_id": str((await seed_artifact_conversation())[0])},
    ):
        b = await client.post(PATH, json={**attachment, **body, "request_id": str(uuid.uuid4())})
        assert b.status_code == 201
        assert b.json()["artifact_id"] != a.json()["artifact_id"]
    assert (
        await client.get(f"/api/uploads/{attachment['source_attachment_id']}")
    ).content == CONTENT
    assert (
        await client.get(f"/api/artifacts/{a.json()['artifact_id']}/download")
    ).content == CONTENT
    many = await client.post(PATH, json={**attachment, "request_id": str(uuid.uuid4())})
    assert many.status_code == 409


@pytest.mark.asyncio
async def test_copy_rechecks_ownership_digest_and_legacy_hash(client, attachment, monkeypatch):
    key = uuid.UUID(attachment["source_attachment_id"])
    async with TestSession() as db:
        row = await db.get(MessageAttachment, key)
        assert row is not None
        row.content_sha256 = None
        await db.commit()
    for field, value, status in [
        ("expected_sha256", "e" * 64, 409),
        ("target_conversation_id", str(uuid.uuid4()), 404),
        ("source_attachment_id", str(uuid.uuid4()), 404),
    ]:
        assert (await client.post(PATH, json={**attachment, field: value})).status_code == status
    assert (await client.post(PATH, json=attachment)).status_code == 201
    monkeypatch.setattr(settings, "document_editor_enabled", False)
    assert (await client.post(PATH, json=attachment)).status_code == 503


@pytest.mark.asyncio
async def test_open_only_current_version_and_end_session(client, attachment, monkeypatch):
    metadata = await client.get(f"/api/uploads/{attachment['source_attachment_id']}/metadata")
    assert metadata.json()["filename"] == "note.md"
    assert "storage_path" not in metadata.json()
    assert (await client.get(f"/api/uploads/{uuid.uuid4()}/metadata")).status_code == 404
    result = (await client.post(PATH, json=attachment)).json()
    url = f"/api/artifacts/{result['artifact_id']}/edit-sessions"
    payload = {"client_protocol": 1, "base_version_id": result["version_id"]}
    for diff in ({"client_protocol": 2}, {"base_version_id": str(uuid.uuid4())}):
        assert (await client.post(url, json={**payload, **diff})).status_code == 409
    opened = await client.post(url, json=payload)
    assert opened.status_code == 201, opened.text
    assert opened.json()["engine_build"].startswith("text-")
    for _ in range(2):
        assert (await client.delete(url + "/" + opened.json()["session_id"])).status_code == 204
    monkeypatch.setattr(settings, "document_editor_enabled", False)
    assert (await client.post(url, json=payload)).status_code == 503


@pytest.fixture
async def editor(client, attachment):
    result = (await client.post(PATH, json=attachment)).json()
    url = f"/api/artifacts/{result['artifact_id']}"
    opened = await client.post(
        url + "/edit-sessions", json={"base_version_id": result["version_id"], "client_protocol": 1}
    )
    return url, {
        "base_version_id": result["version_id"],
        "base_sha256": result["sha256"],
        "operation": "direct_edit",
        "session_id": opened.json()["session_id"],
        "request_id": str(uuid.uuid4()),
        "target_conversation_id": attachment["target_conversation_id"],
    }


async def stage(client, url, meta, data):
    import json

    payload = {"file_sha256": hashlib.sha256(data).hexdigest(), **meta}
    return await client.post(
        url + "/file-proposals",
        data={"meta": json.dumps(payload)},
        files={"file": ("doc.md", data, "text/markdown")},
    )


async def commit(client, url, proposal):
    return await client.post(
        url + "/proposals/" + proposal["proposal_id"] + "/commit",
        json={k: proposal[k] for k in ["digest", "request_id", "base_version_id"]},
    )


@pytest.mark.asyncio
async def test_file_proposal_replay_after_restore_and_conflict(client, editor):
    url, meta = editor
    data = CONTENT.replace(b"header", "담당자 김하늘 · 12월 21일".encode())
    first = await stage(client, url, meta, data)
    assert first.status_code == 202, first.text
    proposal = first.json()
    assert proposal["status"] == "ready"
    assert (await stage(client, url, meta, data)).json() == proposal
    assert (await stage(client, url, meta, data + b"x")).status_code == 409
    race = (await stage(client, url, {**meta, "request_id": str(uuid.uuid4())}, data + b"!")).json()
    assert (await client.get(url + "/download")).content == CONTENT
    saved = await commit(client, url, proposal)
    assert saved.status_code == 201, saved.text
    assert saved.json()["version_number"] == 2
    assert (await commit(client, url, race)).status_code == 409
    assert (await client.get(url + "/download")).content == data
    restore = await client.post(
        url + "/proposals",
        json={
            "mode": "restore",
            "request_id": str(uuid.uuid4()),
            "target_conversation_id": meta["target_conversation_id"],
            "base_version_id": saved.json()["version_id"],
            "restore_version_id": meta["base_version_id"],
        },
    )
    assert (await commit(client, url, restore.json())).json()["version_number"] == 3
    again = (await stage(client, url, meta, data)).json()
    assert again["status"] == "committed" and again["result"] == saved.json()
    assert (await commit(client, url, proposal)).json() == saved.json()
    assert (await client.get(url + "/download")).content == CONTENT
    assert (await client.get(url + "/versions")).json()["current"]["version_number"] == 3


@pytest.mark.asyncio
async def test_file_proposal_checks_session_format_size_and_cancellation(
    client, editor, monkeypatch
):
    from app.services.artifacts import edit_sessions

    url, meta = editor
    for fields, data, code in [
        ({"session_id": str(uuid.uuid4())}, CONTENT, 410),
        ({"file_sha256": "f" * 64}, CONTENT, 409),
        ({"base_sha256": "b" * 64}, CONTENT, 409),
        ({}, b"\x00", 422),
        ({}, b"\xff", 422),
        ({}, b"a" * (edit_sessions.TEXT_LIMIT + 1), 413),
    ]:
        assert (await stage(client, url, {**meta, **fields}, data)).status_code == code
    same = await stage(client, url, meta, CONTENT)
    assert same.status_code == 200 and same.json()["status"] == "unchanged"
    meta["request_id"] = str(uuid.uuid4())
    proposal = (
        await stage(client, url, meta, CONTENT + b"x" * (edit_sessions.TEXT_LIMIT - len(CONTENT)))
    ).json()
    assert (await client.delete(url + "/proposals/" + proposal["proposal_id"])).status_code == 204
    assert (await commit(client, url, proposal)).status_code == 410
    meta["request_id"] = str(uuid.uuid4())
    other = (await stage(client, url, meta, CONTENT + b"x")).json()
    monkeypatch.setattr(settings, "document_editor_enabled", False)
    assert (await commit(client, url, other)).status_code == 503
    assert len((await client.get(url + "/versions")).json()["items"]) == 1
