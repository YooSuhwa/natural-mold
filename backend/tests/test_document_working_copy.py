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
