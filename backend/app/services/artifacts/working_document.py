"""Private, branch-local editing intent. Reads never implicitly bind a document."""

import uuid
from typing import Literal

from fastapi import HTTPException
from pydantic import Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.authz.org_context import OrgContext
from app.config import settings
from app.models.conversation_artifact import ArtifactProposal, ConversationArtifact
from app.models.document_editing import WorkingDocument
from app.schemas.chat_resource_context import ChatResourceReference
from app.schemas.document_editing import EditorInput
from app.services.artifacts import edit_sessions, proposals
from app.services.artifacts.file_proposals import read_base


class Selection(EditorInput):
    start: int = Field(ge=0)
    end: int = Field(gt=0)


class Bind(EditorInput):
    artifact_id: uuid.UUID
    policy: Literal["follow", "pinned"]
    pinned_version_id: uuid.UUID
    expected_generation: int = Field(ge=0)
    selection: Selection | None = None


def check_binding(artifact: ConversationArtifact) -> None:
    from app.services.artifacts import conversions, structured_edits
    from app.storage.document_formats import enabled_formats

    ext = artifact.extension or ""
    if ext in ("hwpx", "hwp", "xlsx", "pdf", "docx", "pptx") and conversions.targets(ext):
        if not settings.document_read_v2 or (ext != "pdf" and ext not in enabled_formats()):
            raise HTTPException(422, "DOCUMENT_READING_DISABLED")
        if artifact.size_bytes > structured_edits.edit_limit(ext):
            raise HTTPException(413, "DOCUMENT_TOO_LARGE")
        return
    edit_sessions.check_format(artifact)


def selection_range(data: bytes, start: int, end: int) -> tuple[int, int]:
    """CodeMirror offsets are UTF-16 code units over LF text without a BOM."""
    try:
        raw = data.decode("utf-8-sig")
        text = raw.replace("\r\n", "\n")
        units = text.encode("utf-16-le")
        if start >= end or end * 2 > len(units) or end - start > 4000:
            raise ValueError
        first = units[: start * 2].decode("utf-16-le")
        chosen = units[start * 2 : end * 2].decode("utf-16-le")
        if not chosen.strip():
            raise ValueError
    except ValueError:
        raise HTTPException(422, "INVALID_SELECTION") from None
    eol = "\r\n" if "\r\n" in raw else "\n"
    offset = (3 if data.startswith(b"\xef\xbb\xbf") else 0) + len(first.replace("\n", eol).encode())
    return offset, offset + len(chosen.replace("\n", eol).encode())


async def lookup(
    db: AsyncSession, context: OrgContext, cid: uuid.UUID, *, lock: bool = False
) -> tuple[str, WorkingDocument | None]:
    if not settings.document_editor_enabled or not settings.artifact_revisions:
        raise HTTPException(503, "EDITOR_DISABLED")
    target = await proposals.destination(db, context, cid, lock=lock)
    branch = target.active_branch_checkpoint_id or ""
    row = await db.get(WorkingDocument, (cid, branch), populate_existing=True, with_for_update=lock)
    return branch, row


async def change(
    db: AsyncSession, context: OrgContext, cid: uuid.UUID, expected: int, body: Bind | None
) -> dict:
    branch, row = await lookup(db, context, cid, lock=True)
    if expected != (row.generation if row else 0):
        raise HTTPException(409, "WORKING_DOCUMENT_CHANGED")
    if not row:
        row = WorkingDocument(conversation_id=cid, branch=branch)
        db.add(row)
    row.generation = expected + 1
    row.artifact_id = None
    row.version_id = None
    row.target_id = None
    row.selection_start = None
    row.selection_end = None
    row.policy = "follow"
    if body:
        artifact = await proposals.source(db, context, body.artifact_id, lock=True)
        check_binding(artifact)
        version = await proposals.version(db, artifact, body.pinned_version_id)
        if body.policy == "follow" and version.id != artifact.current_version_id:
            raise HTTPException(409, "VERSION_CONFLICT")
        if body.selection and body.policy != "follow":
            raise HTTPException(422, "SELECT_CURRENT_DOCUMENT")
        if body.selection:
            edit_sessions.check_format(artifact)
            data = await read_base(db, artifact, version.id, version.sha256)
            row.selection_start, row.selection_end = selection_range(
                data, body.selection.start, body.selection.end
            )
            row.target_id = uuid.uuid4()
        row.artifact_id = artifact.id
        row.version_id = version.id
        row.policy = body.policy
    await db.flush()
    result = await describe(db, context, cid)
    await db.commit()
    return result


async def effective_version(
    db: AsyncSession, row: WorkingDocument, artifact: ConversationArtifact
) -> uuid.UUID:
    if not row.version_id:
        raise HTTPException(409, "WORKING_DOCUMENT_CHANGED")
    latest = artifact.current_version_id
    if latest and row.policy == "follow" and not row.target_id and latest != row.version_id:
        version = await proposals.version(db, artifact, latest)
        origin = (version.metadata_json or {}).get(
            "target_conversation_id", str(artifact.conversation_id)
        )
        if origin == str(row.conversation_id):
            return latest
    return row.version_id


async def describe(db: AsyncSession, context: OrgContext, cid: uuid.UUID) -> dict:
    _, row = await lookup(db, context, cid)
    empty = {"generation": row.generation if row else 0, "document": None}
    if not row or not row.artifact_id:
        return empty
    try:
        artifact = await proposals.source(db, context, row.artifact_id)
        vid = await effective_version(db, row, artifact)
        version = await proposals.version(db, artifact, vid)
    except HTTPException as exc:
        if exc.status_code == 404:
            return empty
        raise
    pending = await db.scalar(
        select(ArtifactProposal)
        .where(
            ArtifactProposal.artifact_id == artifact.id,
            ArtifactProposal.target_id == cid,
            ArtifactProposal.base_version_id == vid,
            ArtifactProposal.result.is_(None),
            ArtifactProposal.expires_at > proposals.now(),
            ArtifactProposal.preview.is_not(None),
            ArtifactProposal.validation["working_generation"].as_integer() == row.generation,
            ArtifactProposal.validation["working_branch"].as_string() == row.branch,
        )
        .order_by(ArtifactProposal.expires_at.desc())
        .limit(1)
    )
    return {
        "generation": row.generation,
        "document": {
            "id": artifact.id,
            "version_id": vid,
            "version_number": version.version_number,
            "name": version.original_filename,
            "policy": row.policy,
            "edit_target_id": row.target_id,
            "current": vid == artifact.current_version_id,
            "proposal": proposals.describe(pending) if pending else None,
        },
    }


async def freeze(
    db: AsyncSession, context: OrgContext, cid: uuid.UUID, ref: ChatResourceReference
) -> dict:
    branch, row = await lookup(db, context, cid)
    if (
        not row
        or row.generation != ref.working_generation
        or row.artifact_id != ref.id
        or row.target_id != ref.edit_target_id
        or not ref.version_id
    ):
        raise HTTPException(409, "WORKING_DOCUMENT_CHANGED")
    artifact = await proposals.source(db, context, ref.id)
    check_binding(artifact)
    if ref.version_id != await effective_version(db, row, artifact):
        raise HTTPException(409, "WORKING_DOCUMENT_CHANGED")
    version = await proposals.version(db, artifact, ref.version_id)
    hint = (
        f"Working document v{version.version_number}. "
        "Use this saved version over prior messages, temporary drafts and older tool output. "
        "Use the totals in the document when available."
    )
    line = (version.metadata_json or {}).get("changed_from_line")
    if isinstance(line, int):
        hint += f" Saved changes begin on line {line}."
    if row.target_id and row.selection_start is not None and row.selection_end is not None:
        data = await read_base(db, artifact, version.id, version.sha256)
        start = data[: row.selection_start].count(b"\n") + 1
        end = data[: row.selection_end].count(b"\n") + 1
        hint += f" User selection on lines {start}-{end}. Only the selected text is editable."
    return {
        "working_generation": row.generation,
        "working_branch": branch,
        "edit_target_id": row.target_id,
        "edit_hint": hint,
    }


async def check_agent_edit(
    db: AsyncSession,
    context: OrgContext,
    artifact: ConversationArtifact,
    proposal: ArtifactProposal,
) -> None:
    details = proposal.validation or {}
    branch, row = await lookup(db, context, proposal.target_id, lock=True)
    if (
        not row
        or row.artifact_id != artifact.id
        or row.generation != details["working_generation"]
        or branch != details["working_branch"]
    ):
        raise HTTPException(409, "WORKING_DOCUMENT_CHANGED")
    check_binding(artifact)
    await read_base(db, artifact, proposal.base_version_id, details["base_sha256"])
    if row.target_id:
        row.target_id = None
        row.selection_start = None
        row.selection_end = None
        row.generation += 1
