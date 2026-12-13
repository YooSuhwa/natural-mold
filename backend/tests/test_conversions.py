import hashlib
import io
import os
import uuid
from zipfile import ZipFile

import pytest
from fastapi import HTTPException

from app.config import settings
from app.services.artifacts import conversions
from tests.artifact_test_helpers import seed_artifact_conversation

PATH = "/api/documents/convert"
TEXT = "# 행사 안내\n\n담당자 김하늘\n\n| 지역 | 출고 |\n| --- | --- |\n| 부산 | 36 |\n".encode()


@pytest.fixture
async def upload(client, monkeypatch, tmp_path):
    monkeypatch.setattr(settings, "document_editor_enabled", True)
    monkeypatch.setattr(settings, "artifact_storage_dir", str(tmp_path / "docs"))
    monkeypatch.setattr(settings, "upload_dir", str(tmp_path / "uploads"))
    monkeypatch.setattr(settings, "app_env", "dev")
    monkeypatch.setattr(
        settings,
        "document_engine_image",
        os.getenv("TEST_DOCUMENT_ENGINE_IMAGE", "sha256:" + "a" * 64),
    )
    cid, _ = await seed_artifact_conversation()
    res = await client.post("/api/uploads", files={"file": ("안내.md", TEXT, "text/markdown")})
    assert res.status_code == 201
    return {
        "request_id": str(uuid.uuid4()),
        "target_conversation_id": str(cid),
        "source": "attachment",
        "source_id": res.json()["id"],
        "source_sha256": hashlib.sha256(TEXT).hexdigest(),
        "target_format": "docx",
        "accept_layout_changes": True,
    }


@pytest.mark.asyncio
async def test_guard_conversion(client, upload, monkeypatch):
    monkeypatch.setattr(conversions, "enabled", lambda ext: ext == "md")
    for diff, status in [
        ({"source_sha256": "a" * 64}, 409),
        ({"accept_layout_changes": False}, 422),
        ({"source_id": str(uuid.uuid4())}, 404),
        ({"target_format": "hwp"}, 422),
    ]:
        assert (await client.post(PATH, json={**upload, **diff})).status_code == status

    async def fail(*args, **kwargs):
        raise HTTPException(503, "DOCUMENT_ENGINE_INTERRUPTED")

    monkeypatch.setattr(conversions.document_engine, "run", fail)
    assert (await client.post(PATH, json=upload)).status_code == 503
    assert (await client.get("/api/uploads/" + upload["source_id"])).content == TEXT


@pytest.mark.asyncio
@pytest.mark.skipif(not os.getenv("TEST_DOCUMENT_ENGINE_IMAGE"), reason="Requires GenOffice")
async def test_convert_upload_and_artifact(client, upload):
    row = await client.post(PATH, json=upload)
    assert row.status_code == 201, row.text
    token = {key: upload[key] for key in ("request_id", "target_conversation_id")}
    assert (await client.post(PATH + "/cancel", json=token)).json() == {"canceled": False}
    assert (await client.post(PATH, json=upload)).json() == row.json()
    assert (await client.get("/api/uploads/" + upload["source_id"])).content == TEXT
    original = (
        await client.post(
            "/api/documents/working-copies",
            json={
                "target_conversation_id": upload["target_conversation_id"],
                "source_attachment_id": upload["source_id"],
                "expected_sha256": upload["source_sha256"],
                "request_id": str(uuid.uuid4()),
                "intent": "resume",
            },
        )
    ).json()
    body = {
        **upload,
        "request_id": str(uuid.uuid4()),
        "source": "artifact",
        "source_id": original["artifact_id"],
        "source_version_id": original["version_id"],
    }
    converted = await client.post(PATH, json=body)
    assert converted.status_code == 201, converted.text
    result = converted.json()
    assert result["version_number"] == 1 and result["artifact_id"] != original["artifact_id"]
    assert (
        await client.get("/api/artifacts/" + original["artifact_id"] + "/download")
    ).content == TEXT
    data = (await client.get("/api/artifacts/" + result["artifact_id"] + "/download")).content
    assert "부산".encode() in ZipFile(io.BytesIO(data)).read("word/document.xml")


def test_block_missing_image():
    with pytest.raises(ValueError, match="Missing image"):
        conversions.markdown(b"Title\n\n![figure](assets/chart.png)", {})


@pytest.mark.asyncio
@pytest.mark.skipif(not os.getenv("TEST_DOCUMENT_ENGINE_IMAGE"), reason="Requires GenOffice")
async def test_image_manifest_roundtrip(client, upload):
    import base64

    icon = base64.b64decode(
        "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAIAAACQd1PeAAAADElEQVR4nGNgYGAAAAAEAAH2FzhVAAAAAElFTkSuQmCC"
    )

    async def add(name, mime, data):
        r = await client.post("/api/uploads", files={"file": (name, data, mime)})
        assert r.status_code == 201
        return r.json()["id"]

    text = TEXT + b"\n![figure](assets/chart.png)"
    source = await add("figures.md", "text/markdown", text)
    image = await add("chart.png", "image/png", icon)
    digest = hashlib.sha256(text).hexdigest()
    copy = await client.post(
        "/api/documents/working-copies",
        json={
            "target_conversation_id": upload["target_conversation_id"],
            "source_attachment_id": source,
            "expected_sha256": digest,
            "request_id": str(uuid.uuid4()),
            "intent": "resume",
            "resources": [
                {
                    "path": "assets/chart.png",
                    "attachment_id": image,
                    "sha256": hashlib.sha256(icon).hexdigest(),
                }
            ],
        },
    )
    assert copy.status_code == 201
    source_doc = copy.json()
    body = {
        **upload,
        "source": "artifact",
        "source_id": source_doc["artifact_id"],
        "source_version_id": source_doc["version_id"],
        "source_sha256": digest,
    }
    converted = await client.post(PATH, json=body)
    assert converted.status_code == 201, converted.text
    raw = (
        await client.get("/api/artifacts/" + converted.json()["artifact_id"] + "/download")
    ).content
    with ZipFile(io.BytesIO(raw)) as z:
        assert [z.read(n) for n in z.namelist() if n.startswith("word/media/")] == [icon]


@pytest.mark.asyncio
@pytest.mark.skipif(not os.getenv("TEST_HANGUL_IMAGE"), reason="Requires Hangul engine")
async def test_hangul_conversion_both_directions(upload, monkeypatch, client):
    monkeypatch.setattr(settings, "document_hangul_image", os.environ["TEST_HANGUL_IMAGE"])
    doc = await client.post(
        "/api/documents/generate-hwpx",
        json={
            "target_conversation_id": upload["target_conversation_id"],
            "title": "접수 대장",
            "paragraphs": ["12월 18일"],
            "request_id": str(uuid.uuid4()),
            "headers": ["항목", "내용"],
            "rows": [["담당자", "김하늘"], ["지역", "서울"]],
        },
    )
    assert doc.status_code == 201, doc.text
    source = doc.json()
    for target in ["hwp", "hwpx"]:
        request = {
            **upload,
            "request_id": str(uuid.uuid4()),
            "source": "artifact",
            "source_id": source["artifact_id"],
            "source_version_id": source["version_id"],
            "source_sha256": source["sha256"],
            "target_format": target,
        }
        response = await client.post(PATH, json=request)
        assert response.status_code == 201, response.text
        assert (await client.post(PATH, json=request)).json() == response.json()
        assert response.json()["artifact_id"] != source["artifact_id"]
        source = response.json()


@pytest.mark.asyncio
async def test_check_access_again_after_engine_returns(client, upload, monkeypatch):
    from app.models.message_attachment import MessageAttachment
    from tests.conftest import TestSession

    monkeypatch.setattr(conversions, "enabled", lambda ext: ext == "md")

    async def revoke(*args, **kwargs):
        async with TestSession() as db:
            row = await db.get(MessageAttachment, uuid.UUID(upload["source_id"]))
            assert row
            await db.delete(row)
            await db.commit()
        return b"must never be published"

    monkeypatch.setattr(conversions, "build", revoke)
    response = await client.post(PATH, json=upload)
    assert response.status_code == 404
    items = await client.get(f"/api/conversations/{upload['target_conversation_id']}/artifacts")
    assert not any(item["display_name"] == "안내.docx" for item in items.json())


@pytest.mark.asyncio
async def test_disabled_flag_at_publication(client, upload, monkeypatch):
    from app.services.artifacts import working_copies

    async def block(*args, **kwargs):
        monkeypatch.setattr(settings, "document_editor_enabled", False)
        return b"unexpected"

    async def no_publish(*args, **kwargs):
        pytest.fail("A disabled conversion must never publish bytes")

    monkeypatch.setattr(conversions, "build", block)
    monkeypatch.setattr(working_copies, "register_document", no_publish)
    monkeypatch.setattr(conversions, "enabled", lambda ext: ext == "md")
    response = await client.post(PATH, json=upload)
    assert response.status_code == 503


@pytest.mark.asyncio
@pytest.mark.skipif(not os.getenv("TEST_DOCUMENT_ENGINE_IMAGE"), reason="Requires GenOffice")
async def test_long_markdown_reads_and_converts_through_last_multibyte_character(client, upload):
    from defusedxml import ElementTree

    raw = ("가" * 350000 + "\r\n\r\n문서 마지막 확인").encode()
    incoming = await client.post("/api/uploads", files={"file": ("전체.md", raw, "text/markdown")})
    assert incoming.status_code == 201
    ref = incoming.json()["id"]
    digest = hashlib.sha256(raw).hexdigest()
    created = await client.post(
        "/api/documents/working-copies",
        json={
            "target_conversation_id": upload["target_conversation_id"],
            "source_attachment_id": ref,
            "expected_sha256": digest,
            "request_id": str(uuid.uuid4()),
            "intent": "resume",
        },
    )
    assert created.status_code == 201, created.text
    copy = created.json()
    assert copy["sha256"] == digest
    url = f"/api/artifacts/{copy['artifact_id']}"
    read = await client.get(url + "/content?full_text=true&version_id=" + copy["version_id"])
    assert read.content == raw
    for item in (
        {"source": "attachment", "source_id": ref},
        {
            "source": "artifact",
            "source_id": copy["artifact_id"],
            "source_version_id": copy["version_id"],
        },
    ):
        converted = await client.post(
            PATH, json={**upload, **item, "source_sha256": digest, "request_id": str(uuid.uuid4())}
        )
        assert converted.status_code == 201, converted.text
        output = await client.get("/api/artifacts/" + converted.json()["artifact_id"] + "/download")
        root = ElementTree.fromstring(ZipFile(io.BytesIO(output.content)).read("word/document.xml"))
        text = "".join(n.text or "" for n in root.findall(".//{*}t"))
        assert text.count("가") == 350000 and text.endswith("문서 마지막 확인")
    assert (await client.get(url + "/download")).content == raw
    assert (await client.get("/api/uploads/" + ref)).content == raw


@pytest.mark.asyncio
async def test_cancel_at_publication_and_replay(client, upload, monkeypatch):
    monkeypatch.setattr(conversions, "enabled", lambda ext: ext == "md")
    token = {key: upload[key] for key in ("request_id", "target_conversation_id")}
    cancel = PATH + "/cancel"
    denied = {**token, "target_conversation_id": str(uuid.uuid4())}
    assert (await client.post(cancel, json=denied)).status_code == 404
    attempts = []

    async def cancel_before_return(*args, **kwargs):
        attempts.append(True)
        for _ in range(2):
            response = await client.post(cancel, json=token)
            assert response.status_code == 200 and response.json() == {"canceled": True}
        return b"must not be published"

    monkeypatch.setattr(conversions, "build", cancel_before_return)
    for _ in range(2):
        response = await client.post(PATH, json=upload)
        assert response.status_code == 409
        assert "CONVERSION_CANCELED" in response.text
    assert attempts == [True]
    items = await client.get(f"/api/conversations/{upload['target_conversation_id']}/artifacts")
    assert not any(item["display_name"] == "안내.docx" for item in items.json())
    assert (await client.get("/api/uploads/" + upload["source_id"])).content == TEXT


@pytest.mark.asyncio
async def test_conversion_queue_deadline(client, upload, monkeypatch):
    import asyncio

    monkeypatch.setattr(conversions, "enabled", lambda ext: ext == "md")
    monkeypatch.setattr(conversions, "CONVERSION_SECONDS", 0.01, raising=False)

    async def queued(*args, **kwargs):
        await asyncio.sleep(0.1)
        return b"invalid"

    monkeypatch.setattr(conversions, "build", queued)
    response = await client.post(PATH, json=upload)
    assert response.status_code == 503 and "CONVERSION_TIMEOUT" in response.text
