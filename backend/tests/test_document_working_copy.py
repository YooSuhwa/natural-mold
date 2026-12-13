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


@pytest.mark.asyncio
async def test_working_generation_version_and_detach(client, editor):
    url, meta = editor
    binding = "/api/conversations/" + meta["target_conversation_id"] + "/working-document"
    assert (await client.get(binding)).json() == {"generation": 0, "document": None}
    body = {
        "artifact_id": url.split("/")[-1],
        "pinned_version_id": meta["base_version_id"],
        "policy": "follow",
        "expected_generation": 0,
    }
    first = await client.put(binding, json=body)
    assert first.status_code == 200, first.text
    assert first.json()["generation"] == 1
    assert (await client.put(binding, json=body)).status_code == 409
    direct = await stage(client, url, meta, CONTENT + b"changed")
    saved = await commit(client, url, direct.json())
    assert (await client.get(binding)).json()["document"]["version_id"] == saved.json()[
        "version_id"
    ]
    pinned = await client.put(binding, json={**body, "expected_generation": 1, "policy": "pinned"})
    assert pinned.json()["document"]["version_id"] == meta["base_version_id"]
    assert not pinned.json()["document"]["current"]
    assert (await client.delete(binding + "?expected_generation=1")).status_code == 409
    assert (await client.delete(binding + "?expected_generation=2")).json() == {
        "generation": 3,
        "document": None,
    }
    assert (await client.put(binding, json={**body, "expected_generation": 2})).status_code == 409
    assert (await client.get(binding)).json()["document"] is None


def test_agent_ranges_preserve_offsets_and_reject_ambiguity():
    from fastapi import HTTPException

    from app.services.artifacts.agent_edits import Replacements, replace_ranges
    from app.services.artifacts.working_document import selection_range

    data = "\ufeff🤝\r\naaa\r\n담당자".encode()
    pair = selection_range(data, 3, 5)

    def edit(*old):
        return Replacements.model_validate({"changes": [{"before": k, "value": "X"} for k in old]})

    assert replace_ranges(data, edit("aa"), *pair) == "\ufeff🤝\r\nXa\r\n담당자".encode()
    assert replace_ranges(data, edit("aaa", "담당자"), None, None) == "\ufeff🤝\r\nX\r\nX".encode()
    for changes in (edit("aa"), edit("담당자", "담당"), edit("missing")):
        with pytest.raises(ValueError, match="Missing or ambiguous target|Overlapping edits"):
            replace_ranges(data, changes, None, None)
    with pytest.raises(HTTPException):
        selection_range(data, 1, 2)


@pytest.mark.asyncio
async def test_chat_edit_uses_saved_facts_and_requires_user_commit(client, editor, monkeypatch):
    from langchain.agents.middleware import ModelRequest
    from langchain_core.language_models.fake_chat_models import FakeListChatModel
    from langchain_core.messages import AIMessage, HumanMessage

    from app.agent_runtime.attachment_inputs import AttachmentInputMiddleware
    from app.models.conversation import Conversation
    from app.models.conversation_run import ConversationRun
    from app.services import document_jobs
    from app.services.artifacts import agent_edits
    from app.services.chat import attachment_inputs
    from app.services.chat_resource_context_integration import (
        freeze_resource_context_payload,
        reauthorize_resource_context_payload,
    )
    from app.services.chat_resource_context_sources import ResourceContextScope
    from tests.authz.unit_scope_fixture import unit_context
    from tests.conftest import TEST_USER_ID

    monkeypatch.setattr(agent_edits, "async_session", TestSession)
    monkeypatch.setattr(attachment_inputs, "async_session", TestSession)
    monkeypatch.setattr(document_jobs, "tenant_sessions", lambda _: TestSession)
    url, meta = editor
    cid = uuid.UUID(meta["target_conversation_id"])
    context = unit_context(TEST_USER_ID)
    text = "\ufeff안녕하세요.\r\n담당자 정하늘\r\n행사일 4월 9일\r\n안녕하세요.\r\n"
    v2 = (await commit(client, url, (await stage(client, url, meta, text.encode())).json())).json()
    binding = f"/api/conversations/{cid}/working-document"
    selected = await client.put(
        binding,
        json={
            "artifact_id": v2["artifact_id"],
            "pinned_version_id": v2["version_id"],
            "policy": "follow",
            "expected_generation": 0,
            "selection": {"start": 0, "end": 6},
        },
    )
    assert selected.status_code == 200, selected.text
    ref = {
        "kind": "artifact",
        "id": v2["artifact_id"],
        "version_id": v2["version_id"],
        "working_generation": 1,
        "edit_target_id": selected.json()["document"]["edit_target_id"],
    }
    question = (
        "선택한 첫 번째 인사말만 ‘반갑습니다.’로 교체해 주세요. 나머지 이름과 날짜는 유지해 주세요."
    )
    async with TestSession() as db:
        chat = await db.get(Conversation, cid)
        assert chat and chat.agent_id
        scope = ResourceContextScope(context, chat.agent_id, cid)
        run = ConversationRun(
            conversation_id=cid,
            org_id=context.org_id,
            tenant_id=context.tenant_id,
            agent_id=chat.agent_id,
            user_id=context.user_id,
            source="ui",
            status="running",
            is_active=True,
        )
        db.add(run)
        await db.commit()
        frozen = await freeze_resource_context_payload(
            db,
            scope,
            {"messages": [{"role": "user", "content": question}], "resource_context": [ref]},
        )
        runtime = await reauthorize_resource_context_payload(db, scope, frozen)
        tagged, inputs = await attachment_inputs.prepare_attachment_inputs(
            db,
            run_id=run.id,
            conversation_id=cid,
            context=context,
            model_id=None,
            attachment_ids=[],
            input_payload=runtime,
            tag_input=True,
        )
    assert inputs
    mid = AttachmentInputMiddleware(inputs, context_window=128000)
    seen = []

    async def capture(request):
        seen.extend(request.messages)
        return AIMessage(content="ok")

    human = HumanMessage(**tagged["messages"][-1])
    wrapped = await mid.awrap_model_call(
        ModelRequest(model=FakeListChatModel(responses=["ok"]), messages=[human]), capture
    )
    assert seen, (str(wrapped), str(mid._blocks)[:220], str(human)[:200])
    rendered = str(seen[0].content)
    assert "정하늘" in rendered and "4월 9일" in rendered and "Working document v2" in rendered
    tool = next(t for t in mid.tools if t.name == "propose_document_edit")
    args = {"alias": "doc1", "changes": [{"before": "안녕하세요.", "value": "반갑습니다."}]}
    assert "blocked" in await tool.ainvoke(
        {"alias": "doc1", "changes": [{"before": "정하늘", "value": "이서준"}]}
    )
    # Returning to the source branch should recover the same draft binding.
    async with TestSession() as db:
        other = await db.get(Conversation, cid)
        assert other is not None
        other.active_branch_checkpoint_id = "sibling"
        await db.commit()
    assert (await client.get(binding)).json()["document"] is None
    assert "blocked" in await tool.ainvoke(args)
    async with TestSession() as db:
        previous = await db.get(Conversation, cid)
        assert previous is not None
        previous.active_branch_checkpoint_id = None
        current = await db.get(ConversationRun, run.id)
        assert current is not None
        current.status = "canceling"
        await db.commit()
    assert (await client.get(binding)).json()["document"]["version_id"] == v2["version_id"]
    assert "blocked" in await tool.ainvoke(args)
    assert (await client.get(binding)).json()["document"]["proposal"] is None
    async with TestSession() as db:
        active = await db.get(ConversationRun, run.id)
        assert active is not None
        active.status = "running"
        await db.commit()
    assert "staged" in await tool.ainvoke(args)
    assert (await client.get(url + "/download")).content == text.encode()
    proposal = (await client.get(binding)).json()["document"]["proposal"]
    assert (await commit(client, url, proposal)).json()["version_number"] == 3
    assert (await client.get(url + "/download")).content == text.replace(
        "안녕하세요.", "반갑습니다.", 1
    ).encode()
    assert "blocked" in await tool.ainvoke(args)
    async with TestSession() as db:
        resumed = await reauthorize_resource_context_payload(db, scope, frozen)
    assert v2["version_id"] in str(resumed)


@pytest.mark.asyncio
async def test_html_full_document_and_approved_relative_image(client, attachment):
    import io

    from PIL import Image

    buf = io.BytesIO()
    Image.new("RGB", (4, 6)).save(buf, "PNG")
    png = buf.getvalue()
    img = await client.post("/api/uploads", files={"file": ("card.png", png, "image/png")})
    data = b'<img src="assets/card.png">' + b" " * 1_050_000 + "<p>끝</p>".encode()
    upload = await client.post("/api/uploads", files={"file": ("app.html", data, "text/html")})
    image = {
        "attachment_id": img.json()["id"],
        "path": "assets/card.png",
        "sha256": hashlib.sha256(png).hexdigest(),
    }
    form = {
        **attachment,
        "source_attachment_id": upload.json()["id"],
        "expected_sha256": hashlib.sha256(data).hexdigest(),
        "resources": [image],
    }
    for diff, expected in [
        ({"sha256": "a" * 64}, 409),
        ({"path": "../card.png"}, 422),
        ({"attachment_id": str(uuid.uuid4())}, 404),
    ]:
        invalid = await client.post(PATH, json={**form, "resources": [{**image, **diff}]})
        assert invalid.status_code == expected
    result = await client.post(PATH, json=form)
    assert result.status_code == 201, result.text
    base = result.json()
    url = "/api/artifacts/" + base["artifact_id"]
    original = await client.get(url + "/content?full_text=true&version_id=" + base["version_id"])
    assert original.content == data
    opened = (
        await client.post(
            url + "/edit-sessions",
            json={"base_version_id": base["version_id"], "client_protocol": 1},
        )
    ).json()
    meta = {
        "base_version_id": base["version_id"],
        "base_sha256": base["sha256"],
        "operation": "direct_edit",
        "session_id": opened["session_id"],
        "request_id": str(uuid.uuid4()),
        "target_conversation_id": attachment["target_conversation_id"],
    }
    after = data.replace("끝".encode(), "완료".encode())
    proposal = await stage(client, url, meta, after)
    assert proposal.status_code == 202, proposal.text
    next_version = (await commit(client, url, proposal.json())).json()
    from datetime import UTC, datetime, timedelta

    from app.models.message_attachment import MessageAttachment
    from app.services.chat.attachments import gc_orphan_attachments

    async with TestSession() as db:
        image_row = await db.get(MessageAttachment, uuid.UUID(img.json()["id"]))
        assert image_row is not None
        image_row.created_at = datetime.now(UTC).replace(tzinfo=None) - timedelta(hours=48)
        await db.commit()
        assert await gc_orphan_attachments(db, retention_hours=24) == 0
    for version in (base, next_version):
        resources = await client.get(url + "/versions/" + version["version_id"] + "/resources")
        assert resources.json()["assets/card.png"].startswith("data:image/png;base64,")
    assert (await client.get(url + "/download")).content == after
    assert (await client.get(upload.json()["url"])).content == data


@pytest.mark.asyncio
async def test_read_scope_and_replay_when_writes_disabled(client, editor, monkeypatch):
    from app.authz.org_context import OrgContext
    from app.exceptions import NotFoundError
    from app.services.artifacts import proposals
    from tests.authz.unit_scope_fixture import unit_context
    from tests.conftest import TEST_USER_ID

    url, meta = editor
    user = unit_context(TEST_USER_ID)
    first = (await stage(client, url, meta, CONTENT + b"v2")).json()
    other = (
        await stage(client, url, {**meta, "request_id": str(uuid.uuid4())}, CONTENT + b"cancel")
    ).json()
    aid = uuid.UUID(url.rsplit("/", 1)[-1])
    for actor in [
        unit_context(uuid.uuid4()),
        OrgContext(org_id=uuid.uuid4(), user_id=user.user_id, tenant_id=user.tenant_id),
        OrgContext(org_id=user.org_id, user_id=user.user_id, tenant_id=uuid.uuid4()),
    ]:
        async with TestSession() as db:
            for write in (False, True):
                with pytest.raises(NotFoundError) as err:
                    await proposals.lookup(
                        db, actor, aid, uuid.UUID(first["proposal_id"]), lock=write
                    )
                assert err.value.status == 404
    saved = await commit(client, url, first)
    assert saved.status_code == 201
    monkeypatch.setattr(settings, "document_editor_enabled", False)
    monkeypatch.setattr(settings, "artifact_revisions", False)
    replay = await commit(client, url, first)
    assert replay.status_code == 200 and replay.json() == saved.json()
    assert (await commit(client, url, other)).status_code == 503
    assert (await client.get(url + "/download")).content == CONTENT + b"v2"
    assert (await client.delete(url + "/proposals/" + other["proposal_id"])).status_code == 204


@pytest.mark.asyncio
async def test_session_rejected_after_revision_expires(client, editor):
    from datetime import timedelta

    from app.models.document_editing import DocumentEditSession
    from app.services.artifacts.proposals import now

    url, meta = editor
    proposal = (await stage(client, url, meta, CONTENT + b"after")).json()
    async with TestSession() as db:
        session = await db.get(DocumentEditSession, uuid.UUID(meta["session_id"]))
        assert session
        session.expires_at = now() - timedelta(seconds=1)
        await db.commit()
    assert (await commit(client, url, proposal)).status_code == 410
    assert (await client.get(url + "/download")).content == CONTENT


@pytest.mark.asyncio
async def test_copy_survives_source_removal(client, attachment):
    result = await client.post(PATH, json=attachment)
    assert result.status_code == 201
    aid = result.json()["artifact_id"]
    async with TestSession() as db:
        row = await db.get(MessageAttachment, uuid.UUID(attachment["source_attachment_id"]))
        assert row
        await db.delete(row)
        await db.commit()
    assert (await client.post(PATH, json=attachment)).status_code == 404
    assert (await client.get(f"/api/artifacts/{aid}/download")).content == CONTENT


@pytest.mark.asyncio
async def test_outage_after_proposal_does_not_publish_partial(client, editor, monkeypatch):
    from app.services.artifacts import proposal_objects

    url, meta = editor
    row = (await stage(client, url, meta, CONTENT + b"edited")).json()
    original = proposal_objects.persist_preview

    async def interrupted(*args, **kwargs):
        await original(*args, **kwargs)
        raise OSError("worker interrupted")

    with monkeypatch.context() as patch:
        patch.setattr(proposal_objects, "persist_preview", interrupted)
        with pytest.raises(OSError, match="worker interrupted"):
            await commit(client, url, row)
    assert (await client.get(url + "/download")).content == CONTENT
    assert (await commit(client, url, row)).status_code == 201
    assert (await commit(client, url, row)).status_code == 200
    assert len((await client.get(url + "/versions")).json()["items"]) == 2
