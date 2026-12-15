import hashlib
import json
import uuid
from types import SimpleNamespace as Obj
from unittest.mock import AsyncMock, MagicMock

import pytest
from fastapi import HTTPException

from app.services.artifacts import chat_revisions as chat
from app.services.artifacts import file_proposals
from app.services.artifacts import structured_edits as edits


@pytest.fixture
def selected(monkeypatch, tmp_path):
    cid, run, parent, original, latest = (uuid.uuid4() for _ in range(5))
    db, ctx = MagicMock(), MagicMock()
    db.scalars = AsyncMock(return_value=MagicMock())
    db.scalars.return_value.all.return_value = []
    item = Obj(
        id=uuid.uuid4(),
        conversation_id=parent,
        extension="xlsx",
        current_version_id=latest,
        display_name="예약.xlsx",
        tenant_id="tenant",
    )
    path = tmp_path / "selected"
    path.write_bytes(b"selected")
    digest = hashlib.sha256(path.read_bytes()).hexdigest()
    version = Obj(
        id=original,
        version_number=2,
        artifact_id=item.id,
        size_bytes=8,
        original_filename=item.display_name,
        object_key="selected",
        sha256=digest,
    )
    ref = {
        "document_kind": "artifact",
        "source_id": str(item.id),
        "id": str(original),
        "source_conversation": str(parent),
        "content_sha256": digest,
        "filename": item.display_name,
        "annotation_scope": '[{"cells":"F12","sheet":"hash"}]',
    }
    refs = [ref]
    monkeypatch.setattr(chat, "active", AsyncMock(return_value=refs))
    monkeypatch.setattr(chat, "private_artifact_predicate", lambda ctx: True)
    monkeypatch.setattr(chat.proposals, "source", AsyncMock(return_value=item))
    monkeypatch.setattr(chat.proposals, "version", AsyncMock(return_value=version))
    backend = Obj(local_path=AsyncMock(return_value=path))
    monkeypatch.setattr(file_proposals, "get_artifact_storage_backend", lambda: backend)
    monkeypatch.setattr(
        edits,
        "get_fields",
        AsyncMock(return_value=[{"kind": "cell", "index": 1, "address": "F12", "value": "108"}]),
    )
    monkeypatch.setattr(
        edits.office_fields, "sheet_context", lambda blob: {"calculated": {"I12": {"value": "0.9"}}}
    )
    monkeypatch.setattr(edits.document_engine, "enabled", lambda kind: True)
    monkeypatch.setattr(edits.document_engine, "image", lambda kind: "test")
    return Obj(
        args=(db, ctx, cid, run),
        db=db,
        ctx=ctx,
        refs=refs,
        ref=ref,
        item=item,
        path=path,
        version=version,
        backend=backend,
    )


@pytest.mark.asyncio
@pytest.mark.parametrize("name", ["", "예약.xlsx"])
async def test_side_question_reopens_only_the_pinned_document(selected, name):
    s = selected
    result = json.loads(await chat.inspect(s.db, s.ctx, s.args[2], s.args[3], "xlsx", name, None))
    assert result["version_id"] == str(s.version.id)
    assert result["version"] == 2 and result["editable"] is False and result["pdf"] is False
    assert result["fields"][0]["value"] == "108"
    assert result["read_only"]["calculated"]["I12"]["value"] == "0.9"
    chat.proposals.source.assert_awaited_once_with(s.db, s.ctx, s.item.id)
    chat.proposals.version.assert_awaited_once_with(s.db, s.item, s.version.id)
    edits.get_fields.assert_awaited_once_with(b"selected", "xlsx")
    s.db.scalars.assert_not_awaited()
    with pytest.raises(ValueError, match="No unique document"):
        await chat.find_one(s.db, s.ctx, s.args[2], s.refs, "xlsx", name)


@pytest.mark.asyncio
async def test_branch_metadata_does_not_read_file_or_claim_latest(selected):
    s = selected
    result = json.loads(
        await chat.inspect(s.db, s.ctx, s.args[2], s.args[3], "xlsx", "", None, True)
    )
    assert result["version"] == 2 and not result["editable"] and not result["pdf"]
    assert "fields" not in result
    s.backend.local_path.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "issue", ["name", "format", "parent", "hash", "size", "body", "ambiguous", "removed"]
)
async def test_branch_read_rejects_mismatch_and_does_not_fall_back_to_other_files(selected, issue):
    s = selected
    if issue == "name":
        s.ref["filename"] = "다른.xlsx"
    if issue == "format":
        s.item.extension = "docx"
    if issue == "parent":
        s.item.conversation_id = uuid.uuid4()
    if issue == "hash":
        s.ref["content_sha256"] = "a" * 64
    if issue == "size":
        s.version.size_bytes = edits.edit_limit("xlsx") + 1
    if issue == "body":
        s.path.write_bytes(b"tampered")
    if issue == "ambiguous":
        s.refs.append(dict(s.ref))
    if issue == "removed":
        chat.proposals.source.side_effect = HTTPException(404, "unavailable")
    with pytest.raises((ValueError, HTTPException)):
        await chat.inspect(s.db, s.ctx, s.args[2], s.args[3], "xlsx", "예약.xlsx", None)
    s.db.scalars.assert_not_awaited()
    edits.get_fields.assert_not_awaited()


@pytest.mark.asyncio
async def test_real_side_chat_reads_annotated_parent_without_acquiring_write_authority(
    client, monkeypatch, tmp_path
):
    from app.exceptions import NotFoundError
    from app.models.conversation import Conversation
    from app.models.conversation_artifact import ArtifactVersion, ConversationArtifact
    from app.models.conversation_run import ConversationRun
    from tests.authz.unit_scope_fixture import unit_context
    from tests.conftest import TestSession
    from tests.test_conversations_router import _seed_agent

    aid, _ = await _seed_agent()
    new = await client.post(f"/api/agents/{aid}/conversations", json={"title": "원본"})
    parent = uuid.UUID(new.json()["id"])
    side_id = uuid.UUID((await client.post(f"/api/conversations/{parent}/side-chats")).json()["id"])
    monkeypatch.setattr(edits.document_engine, "enabled", lambda _: True)
    monkeypatch.setattr(edits.document_engine, "image", lambda _: "test")
    async with TestSession() as db:
        side = await db.get(Conversation, side_id)
        assert side and side.side_chat_parent_id == parent
        ctx = unit_context(side.user_id)
        common = {
            "agent_id": aid,
            "user_id": side.user_id,
            "org_id": side.org_id,
            "tenant_id": side.tenant_id,
        }
        version_id, item_id = uuid.uuid4(), uuid.uuid4()
        original = "예약.xlsx"
        digest = hashlib.sha256(b"version2").hexdigest()
        item = ConversationArtifact(
            id=item_id,
            conversation_id=parent,
            assistant_msg_id="m",
            logical_path=original,
            display_name=original,
            extension="xlsx",
            mime_type="application/octet-stream",
            artifact_kind="data",
            size_bytes=8,
            sha256=digest,
            current_version_id=version_id,
            **common,
        )
        db.add(item)
        await db.flush()
        db.add(
            ArtifactVersion(
                id=version_id,
                artifact_id=item_id,
                version_number=2,
                object_key="sheet",
                original_filename=original,
                size_bytes=8,
                sha256=digest,
            )
        )
        ref = {
            "id": str(version_id),
            "document_kind": "artifact",
            "source_id": str(item_id),
            "source_conversation": str(parent),
            "filename": original,
            "content_sha256": digest,
            "annotation_scope": '[{"cells":"F12","sheet":"hash"}]',
        }
        run = ConversationRun(
            id=uuid.uuid4(),
            conversation_id=side_id,
            source="chat",
            run_source="CHAT",
            is_active=True,
            status="running",
            metadata_json={"attachment_inputs": {"items": [ref]}},
            **common,
        )
        db.add(run)
        await db.flush()
        path = tmp_path / "pinned"
        path.write_bytes(b"version2")
        backend = Obj(local_path=AsyncMock(return_value=path))
        monkeypatch.setattr(file_proposals, "get_artifact_storage_backend", lambda: backend)
        monkeypatch.setattr(
            edits, "get_fields", AsyncMock(return_value=[{"kind": "cell", "value": "108"}])
        )
        monkeypatch.setattr(edits.office_fields, "sheet_context", lambda _: {"labels": {}})
        output = json.loads(await chat.inspect(db, ctx, side_id, run.id, "xlsx", "", None))
        assert output["version"] == 2 and output["fields"][0]["value"] == "108"
        assert output["editable"] is False and output["pdf"] is False
        with pytest.raises(NotFoundError):
            await chat.active(db, ctx, side_id, run.id)
        run.metadata_json = {"attachment_inputs": {"items": []}}
        await db.flush()
        with pytest.raises(ValueError, match="annotated parent"):
            await chat.inspect(db, ctx, side_id, run.id, "xlsx", original, None)
