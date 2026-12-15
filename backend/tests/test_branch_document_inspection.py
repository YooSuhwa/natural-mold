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
