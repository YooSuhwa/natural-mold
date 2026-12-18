from __future__ import annotations

import asyncio
import hashlib
import uuid
from datetime import UTC, datetime, timedelta
from typing import Literal

from fastapi import HTTPException
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import or_, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import undefer

from app.authz.artifact_scope import private_artifact_predicate
from app.authz.org_context import OrgContext
from app.authz.scoping import private_scope_predicate
from app.config import settings
from app.error_codes import file_not_found
from app.models.conversation import Conversation
from app.models.conversation_artifact import ArtifactProposal, ArtifactVersion, ConversationArtifact
from app.services.artifact_storage import get_artifact_storage_backend
from app.services.artifacts import proposal_objects
from app.services.artifacts.docx_revision import edit_docx, read_spec
from app.services.document_jobs import document_mime


class Change(BaseModel):
    model_config = ConfigDict(extra="forbid")
    op: Literal["replace"]
    before: str | None = Field(default=None, min_length=1, max_length=4000)
    path: str | None = Field(default=None, min_length=1, max_length=120)
    value: str = Field(max_length=4000)


class ProposalRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    target_conversation_id: uuid.UUID
    base_version_id: uuid.UUID
    request_id: uuid.UUID
    mode: Literal["edit", "restore", "copy"]
    restore_version_id: uuid.UUID | None = None
    changes: list[Change] = Field(default_factory=list, max_length=20)


class Confirmation(BaseModel):
    model_config = ConfigDict(extra="forbid")
    base_version_id: uuid.UUID
    request_id: uuid.UUID
    digest: str = Field(pattern=r"^[a-f0-9]{64}$")


def now() -> datetime:
    return datetime.now(UTC).replace(tzinfo=None)


def replace_once(text: str, change: Change) -> str:
    if (
        not change.before
        or change.path
        or text.count(change.before) != 1
        or change.before == change.value
    ):
        raise HTTPException(422, "Expected one unambiguous text replacement")
    return text.replace(change.before, change.value, 1)


def revise(data: bytes, name: str, mime: str, changes: list[Change]) -> tuple[bytes, dict]:
    if not changes:
        return data, {}
    if mime.startswith("text/"):
        text = data.decode()
        for change in changes:
            text = replace_once(text, change)
        return text.encode(), {}
    if not name.lower().endswith(".docx"):
        raise HTTPException(422, "Unsupported edit format")
    document_mime(name, mime, data)
    return edit_docx(data, [(change.path, change.before, change.value) for change in changes])


async def source(
    db: AsyncSession, context: OrgContext, artifact_id: uuid.UUID, *, lock: bool = False
) -> ConversationArtifact:
    stmt = select(ConversationArtifact).where(
        private_artifact_predicate(context),
        ConversationArtifact.id == artifact_id,
        ConversationArtifact.status == "ready",
    )
    if lock:
        stmt = stmt.with_for_update().execution_options(populate_existing=True)
    artifact = await db.scalar(stmt)
    if artifact is None or (artifact.metadata_json or {}).get("goal_output_sha256"):
        raise file_not_found()
    return artifact


async def destination(
    db: AsyncSession, context: OrgContext, target_id: uuid.UUID, *, lock: bool = False
) -> Conversation:
    stmt = select(Conversation).where(
        private_scope_predicate(Conversation, context),
        Conversation.id == target_id,
        Conversation.source == "ui",
    )
    if lock:
        from app.authz.organization_execution_locks import held_conversation

        if held_conversation(db, target_id, context=context) is None:
            stmt = stmt.with_for_update()
    row = await db.scalar(stmt)
    if row is None or row.agent_id is None:
        raise file_not_found()
    return row


async def version(
    db: AsyncSession, artifact: ConversationArtifact, version_id: uuid.UUID
) -> ArtifactVersion:
    v = await db.scalar(
        select(ArtifactVersion).where(
            ArtifactVersion.artifact_id == artifact.id, ArtifactVersion.id == version_id
        )
    )
    if v is None:
        raise file_not_found()
    return v


async def editable_fields(
    db: AsyncSession, context: OrgContext, artifact_id: uuid.UUID, version_id: uuid.UUID
) -> dict:
    artifact = await source(db, context, artifact_id)
    chosen = await version(db, artifact, version_id)
    if chosen.size_bytes > 20 * 1024**2 or not chosen.original_filename.lower().endswith(".docx"):
        raise file_not_found()
    path = await get_artifact_storage_backend().local_path(
        object_key=chosen.object_key, tenant_id=artifact.tenant_id
    )

    def extract() -> dict:
        data = path.read_bytes()
        if len(data) != chosen.size_bytes or hashlib.sha256(data).hexdigest() != chosen.sha256:
            raise file_not_found()
        document_mime(chosen.original_filename, chosen.media_type(artifact), data)
        _, fields, _ = read_spec(data)
        return {
            "items": [
                {"path": key, "value": value}
                for key, value in fields.items()
                if 0 < len(value) <= 4000
            ]
        }

    try:
        return await asyncio.to_thread(extract)
    except (ValueError, OSError, KeyError) as exc:
        raise file_not_found() from exc


def describe(row: ArtifactProposal) -> dict:
    return {
        "proposal_id": row.id,
        "request_id": row.request_id,
        "base_version_id": row.base_version_id,
        "status": "committed" if row.result else "ready",
        "digest": row.digest,
        "mode": row.mode,
        "expires_at": row.expires_at,
        "result": row.result,
        "validation": row.validation,
        "preview_url": f"/api/artifacts/{row.artifact_id}/proposals/{row.id}/preview",
    }


async def expire_previews(db: AsyncSession) -> int:
    """Discard abandoned private previews while retaining request and replay information."""
    expired = await db.execute(
        select(ArtifactProposal, ConversationArtifact, ArtifactVersion.version_number)
        .join(ConversationArtifact, ArtifactProposal.artifact_id == ConversationArtifact.id)
        .join(
            ArtifactVersion,
            (ArtifactVersion.id == ArtifactProposal.base_version_id)
            & (ArtifactVersion.artifact_id == ConversationArtifact.id),
        )
        .where(
            ArtifactProposal.preview.is_not(None),
            or_(ArtifactProposal.expires_at <= now(), ConversationArtifact.status == "deleted"),
            ArtifactProposal.result.is_(None),
        )
        .order_by(ArtifactProposal.expires_at, ArtifactProposal.id)
        .limit(500)
        .with_for_update(of=ArtifactProposal, skip_locked=True)
    )
    count = 0
    for row, artifact, number in expired:
        await proposal_objects.discard_preview(db, row, artifact, number)
        count += 1
    await db.commit()
    return count


async def cancel(db: AsyncSession, row: ArtifactProposal, artifact: ConversationArtifact) -> None:
    base = await version(db, artifact, row.base_version_id)
    await proposal_objects.discard_preview(db, row, artifact, base.version_number)
    await db.commit()


async def propose(
    db: AsyncSession, context: OrgContext, artifact_id: uuid.UUID, request: ProposalRequest
) -> dict:
    if (request.mode == "restore") != (request.restore_version_id is not None) or (
        request.mode == "edit"
    ) != bool(request.changes):
        raise HTTPException(422, "Invalid proposal mode")
    target = await destination(db, context, request.target_conversation_id, lock=True)
    artifact = await source(db, context, artifact_id)
    fingerprint = hashlib.sha256(request.model_dump_json().encode()).hexdigest()
    existing = await db.scalar(
        select(ArtifactProposal)
        .options(undefer(ArtifactProposal.preview))
        .where(
            ArtifactProposal.target_id == target.id,
            ArtifactProposal.request_id == request.request_id,
        )
    )
    if existing:
        if existing.artifact_id != artifact_id or existing.request_hash != fingerprint:
            raise HTTPException(409, "REQUEST_CONFLICT")
        check_active(existing)
        return describe(existing)
    if not settings.artifact_revisions:
        raise HTTPException(503, "ARTIFACT_REVISIONS_DISABLED")
    base = await version(db, artifact, request.base_version_id)
    if request.mode != "copy" and base.id != artifact.current_version_id:
        raise HTTPException(409, "VERSION_CONFLICT")
    chosen = (
        await version(db, artifact, request.restore_version_id)
        if request.restore_version_id
        else base
    )
    if chosen.size_bytes > 20 * 1024**2 or chosen.media_type(artifact) != artifact.mime_type:
        raise HTTPException(422, "Version cannot be staged")
    try:
        path = await get_artifact_storage_backend().local_path(
            object_key=chosen.object_key, tenant_id=artifact.tenant_id
        )
        data = await asyncio.to_thread(path.read_bytes)
        if len(data) != chosen.size_bytes or hashlib.sha256(data).hexdigest() != chosen.sha256:
            raise file_not_found()
        preview, validation = await asyncio.to_thread(
            revise, data, chosen.original_filename, artifact.mime_type, request.changes
        )
    except (OSError, ValueError, KeyError) as exc:
        raise file_not_found() from exc
    if len(preview) > 20 * 1024**2:
        raise HTTPException(413, "Document exceeds proposal size")
    row = ArtifactProposal(
        artifact_id=artifact.id,
        target_id=target.id,
        mode=request.mode,
        request_id=request.request_id,
        base_version_id=base.id,
        request_hash=fingerprint,
        digest=hashlib.sha256(preview).hexdigest(),
        preview=preview,
        validation={**validation, "source_version_id": str(chosen.id)},
        expires_at=now() + timedelta(hours=24),
    )
    db.add(row)
    await db.flush()
    result = describe(row)
    await db.commit()
    return result


def check_active(row: ArtifactProposal) -> None:
    if row.result is None and (row.expires_at <= now() or row.preview is None):
        raise HTTPException(410, "Proposal expired or canceled")


async def lookup(
    db: AsyncSession,
    context: OrgContext,
    artifact_id: uuid.UUID,
    proposal_id: uuid.UUID,
    *,
    lock: bool = False,
) -> tuple[ArtifactProposal, ConversationArtifact, Conversation]:
    if lock and settings.document_editor_enabled:
        target_id = await db.scalar(
            select(ArtifactProposal.target_id)
            .join(ConversationArtifact, ConversationArtifact.id == ArtifactProposal.artifact_id)
            .where(
                private_artifact_predicate(context),
                ArtifactProposal.artifact_id == artifact_id,
                ArtifactProposal.id == proposal_id,
            )
        )
        if target_id is None:
            raise file_not_found()
        await destination(db, context, target_id, lock=True)
    artifact = await source(db, context, artifact_id, lock=lock)
    stmt = (
        select(ArtifactProposal)
        .where(ArtifactProposal.id == proposal_id, ArtifactProposal.artifact_id == artifact.id)
        .options(undefer(ArtifactProposal.preview))
    )
    row = await db.scalar(stmt.with_for_update() if lock else stmt)
    if row is None:
        raise file_not_found()
    target = await destination(db, context, row.target_id)
    check_active(row)
    return row, artifact, target


async def confirm(
    db: AsyncSession,
    context: OrgContext,
    artifact_id: uuid.UUID,
    proposal_id: uuid.UUID,
    body: Confirmation,
    *,
    revision_run_id: uuid.UUID | None = None,
) -> tuple[dict, bool]:
    row, artifact, target = await lookup(db, context, artifact_id, proposal_id, lock=True)
    if (row.base_version_id, row.request_id, row.digest) != (
        body.base_version_id,
        body.request_id,
        body.digest,
    ):
        raise HTTPException(409, "PROPOSAL_MISMATCH")
    if row.result:
        return row.result, False
    if not settings.artifact_revisions:
        raise HTTPException(503, "ARTIFACT_REVISIONS_DISABLED")
    if row.preview is None or hashlib.sha256(row.preview).hexdigest() != body.digest:
        raise HTTPException(409, "PROPOSAL_MISMATCH")
    from app.services.artifacts.file_proposals import check_confirmation

    await check_confirmation(db, artifact, row)
    if (row.validation or {}).get("operation") in ("agent_edit", "agent_convert"):
        from app.services.artifacts.working_document import check_agent_edit

        await check_agent_edit(db, context, artifact, row)
    if row.mode == "convert":
        from app.services.artifacts.conversions import commit_agent

        return await commit_agent(db, context, artifact, row, target.agent_id)
    resource_meta = {}
    if artifact.extension in ("md", "markdown", "html", "htm"):
        source_id = (row.validation or {}).get("source_version_id") or str(row.base_version_id)
        chosen = await version(db, artifact, uuid.UUID(source_id))
        if images := (chosen.metadata_json or {}).get("resources"):
            from app.services.artifacts.document_resources import ImageResource, resolve

            await resolve(db, context, [ImageResource.model_validate(image) for image in images])
            resource_meta = {"resources": images}
    if row.mode == "copy":
        artifact = ConversationArtifact(
            id=proposal_objects.copy_id(row),
            conversation_id=target.id,
            agent_id=target.agent_id,
            user_id=context.user_id,
            tenant_id=context.tenant_id,
            org_id=context.org_id,
            assistant_msg_id=str(row.id),
            logical_path=artifact.logical_path,
            display_name=artifact.display_name,
            extension=artifact.extension,
            artifact_kind=artifact.artifact_kind,
            mime_type=artifact.mime_type,
            sha256=row.digest,
            size_bytes=len(row.preview),
            status="ready",
        )
        db.add(artifact)
        await db.flush()
        number = 1
    else:
        if artifact.current_version_id != row.base_version_id:
            raise HTTPException(409, "VERSION_CONFLICT")
        number = (await version(db, artifact, row.base_version_id)).version_number + 1
    vid = proposal_objects.version_id(row)
    stored = await proposal_objects.persist_preview(row, artifact, number, row.preview)
    db.add(
        ArtifactVersion(
            id=vid,
            artifact_id=artifact.id,
            version_number=number,
            object_key=stored.object_key,
            storage_provider=stored.storage_provider,
            bucket=stored.bucket,
            original_filename=artifact.display_name,
            size_bytes=len(row.preview),
            sha256=row.digest,
            metadata_json={
                "mime_type": artifact.mime_type,
                "proposal_id": str(row.id),
                "parent_version_id": str(row.base_version_id) if row.mode != "copy" else None,
                "mode": row.mode,
                "target_conversation_id": str(target.id),
                **(row.validation or {}),
                **resource_meta,
                **({"revision_run_id": str(revision_run_id)} if revision_run_id else {}),
            },
        )
    )
    if resource_meta:
        from app.services.artifacts.document_resources import retain

        await retain(db, vid, resource_meta["resources"])
    artifact.current_version_id = vid
    artifact.sha256 = row.digest
    artifact.size_bytes = len(row.preview)
    artifact.updated_at = now()
    result = {
        "artifact_id": str(artifact.id),
        "version_id": str(vid),
        "sha256": row.digest,
        "version_number": number,
    }
    row.result = result
    row.preview = None
    await db.commit()
    return result, True
