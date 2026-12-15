"""Make an independent versioned artifact only after an explicit owner request."""

from __future__ import annotations

import asyncio
import hashlib
import uuid
from pathlib import Path
from typing import Literal

from fastapi import HTTPException
from pydantic import Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.authz.attachment_scope import load_private_attachment
from app.authz.org_context import OrgContext
from app.authz.private_actor import PrivateResourceActor, resolve_private_actor
from app.authz.scoping import private_scope_predicate
from app.config import settings
from app.error_codes import file_not_found
from app.models.conversation_artifact import ArtifactVersion, ConversationArtifact
from app.models.document_editing import DocumentCopyRequest, DocumentWorkingCopy
from app.models.message_attachment import MessageAttachment
from app.schemas.document_editing import MAX_EDIT_BYTES, EditorInput, Sha256
from app.services.artifact_paths import artifact_kind_for
from app.services.artifacts import document_engine, document_resources, proposals
from app.services.artifacts.proposal_objects import persist_bytes
from app.services.document_jobs import DOCUMENT_MIMES
from app.storage.paths import ForeignTenantPathError, upload_file_path


class WorkingCopyRequest(EditorInput):
    source_attachment_id: uuid.UUID
    expected_sha256: Sha256
    target_conversation_id: uuid.UUID
    request_id: uuid.UUID
    intent: Literal["resume", "new"]
    resources: list[document_resources.ImageResource] = Field(default_factory=list, max_length=16)


def read_upload(row: MessageAttachment, expected: str) -> bytes:
    if row.size_bytes > MAX_EDIT_BYTES:
        raise HTTPException(413, "DOCUMENT_TOO_LARGE")
    try:
        path = upload_file_path(row.storage_path, row.tenant_id)
        if path.is_symlink() or not path.is_file():
            raise file_not_found()
        with path.open("rb") as source:
            data = source.read(MAX_EDIT_BYTES + 1)
    except (ForeignTenantPathError, OSError):
        raise file_not_found() from None
    digest = hashlib.sha256(data).hexdigest()
    if (
        len(data) != row.size_bytes
        or digest != expected
        or row.content_sha256 not in (None, digest)
    ):
        raise HTTPException(409, "SOURCE_CHANGED")
    return data


def version_result(item: ArtifactVersion) -> dict:
    return {
        "artifact_id": str(item.artifact_id),
        "version_id": str(item.id),
        "version_number": item.version_number,
        "sha256": item.sha256,
    }


async def register_document(
    db: AsyncSession,
    context: OrgContext,
    target_id: uuid.UUID,
    agent_id: uuid.UUID | None,
    *,
    name: str,
    mime: str,
    data: bytes,
    operation: str,
    publication_id: uuid.UUID,
    metadata: dict,
    chat_run_id: uuid.UUID | None = None,
) -> ArtifactVersion:
    if chat_run_id and (operation != "convert" or mime != "application/pdf"):
        raise ValueError("Invalid chat publication")
    ext = Path(name).suffix.lower().lstrip(".")
    digest = hashlib.sha256(data).hexdigest()
    item = ConversationArtifact(
        id=uuid.uuid5(publication_id, "document"),
        conversation_id=target_id,
        agent_id=agent_id,
        user_id=context.user_id,
        org_id=context.org_id,
        tenant_id=context.tenant_id,
        assistant_msg_id=str(chat_run_id or publication_id),
        source_tool_name="export_saved_pdf" if chat_run_id else operation,
        logical_path=f"pdf/{publication_id}/{name}" if chat_run_id else name,
        display_name=name,
        extension=ext,
        artifact_kind=artifact_kind_for(mime, ext),
        mime_type=mime,
        sha256=digest,
        size_bytes=len(data),
        status="ready",
    )
    db.add(item)
    await db.flush()
    vid = uuid.uuid5(publication_id, "version-1")
    stored = await persist_bytes(item, 1, vid, data, digest)
    version = ArtifactVersion(
        id=vid,
        artifact_id=item.id,
        version_number=1,
        object_key=stored.object_key,
        storage_provider=stored.storage_provider,
        bucket=stored.bucket,
        original_filename=name,
        size_bytes=len(data),
        sha256=digest,
        metadata_json={"mime_type": mime, "operation": operation, "actor_kind": "user", **metadata},
    )
    db.add(version)
    item.current_version_id = vid
    await db.flush()
    if metadata.get("resources"):
        await document_resources.retain(db, vid, metadata["resources"])
    return version


async def create_working_copy(
    db: AsyncSession, context: OrgContext, body: WorkingCopyRequest
) -> tuple[dict, bool]:
    if not settings.document_editor_enabled or not settings.artifact_revisions:
        raise HTTPException(503, "DOCUMENT_EDITOR_DISABLED")
    await resolve_private_actor(
        db, PrivateResourceActor(context.user_id, context.org_id, context.tenant_id)
    )
    target = await proposals.destination(db, context, body.target_conversation_id, lock=True)
    attachment = await load_private_attachment(db, body.source_attachment_id, context)
    if attachment is None:
        raise file_not_found()
    await db.refresh(attachment, with_for_update=True)
    attachment = await load_private_attachment(db, body.source_attachment_id, context)
    if attachment is None:
        raise file_not_found()
    name = Path(attachment.filename).name
    ext = Path(name).suffix.lower()[1:]
    binary = ext in {"hwpx", "docx", "pptx", "xlsx", "pdf"} and document_engine.enabled(ext)
    if (not binary and ext not in {"md", "markdown", "html", "htm"}) or any(
        ord(c) < 32 or c == "\\" for c in name
    ):
        raise HTTPException(422, "UNSUPPORTED_DOCUMENT")
    data = await asyncio.to_thread(read_upload, attachment, body.expected_sha256)
    if binary:
        from app.services.artifacts import structured_edits

        try:
            if (
                body.resources
                or len(data) > 4 * 1024**2
                or not await structured_edits.get_fields(data, ext)
            ):
                raise ValueError("Unsupported form")
        except (ValueError, KeyError):
            raise HTTPException(422, "UNSUPPORTED_DOCUMENT") from None
    try:
        if not binary:
            data.decode("utf-8-sig")
    except UnicodeDecodeError:
        raise HTTPException(422, "INVALID_TEXT_ENCODING") from None
    await document_resources.resolve(db, context, body.resources)
    fingerprint = hashlib.sha256(body.model_dump_json(exclude_defaults=True).encode()).hexdigest()
    prior = await db.get(DocumentCopyRequest, (target.id, body.request_id))
    if prior is not None:
        if prior.request_hash != fingerprint:
            raise HTTPException(409, "REQUEST_CONFLICT")
        item = await proposals.source(db, context, prior.artifact_id)
        return version_result(await proposals.version(db, item, prior.version_id)), False

    selected = None
    if body.intent == "resume":
        choices = list(
            await db.scalars(
                select(ConversationArtifact)
                .join(
                    DocumentWorkingCopy, DocumentWorkingCopy.artifact_id == ConversationArtifact.id
                )
                .where(
                    DocumentWorkingCopy.source_attachment_id == attachment.id,
                    DocumentWorkingCopy.source_sha256 == body.expected_sha256,
                    ConversationArtifact.conversation_id == target.id,
                    ConversationArtifact.status == "ready",
                    private_scope_predicate(ConversationArtifact, context),
                )
                .limit(2)
            )
        )
        if len(choices) > 1:
            raise HTTPException(409, "WORKING_COPY_AMBIGUOUS")
        if choices:
            selected = choices[0]
    if selected is None:
        publication_id = uuid.uuid5(target.id, f"copy:{body.request_id}:{fingerprint}")
        version = await register_document(
            db,
            context,
            target.id,
            target.agent_id,
            name=name,
            mime="application/pdf"
            if ext == "pdf"
            else DOCUMENT_MIMES[ext]
            if binary
            else "text/html"
            if name.lower().endswith((".html", ".htm"))
            else "text/markdown",
            data=data,
            operation="working_copy",
            publication_id=publication_id,
            metadata={
                "source_sha256": body.expected_sha256,
                "resources": [item.model_dump(mode="json") for item in body.resources],
            },
        )
        db.add(
            DocumentWorkingCopy(
                artifact_id=version.artifact_id,
                source_attachment_id=attachment.id,
                source_sha256=body.expected_sha256,
            )
        )
    else:
        if selected.current_version_id is None:
            raise file_not_found()
        version = await proposals.version(db, selected, selected.current_version_id)
        if body.resources and (version.metadata_json or {}).get("resources", []) != [
            item.model_dump(mode="json") for item in body.resources
        ]:
            raise HTTPException(409, "RESOURCES_CHANGED")
    db.add(
        DocumentCopyRequest(
            target_id=target.id,
            request_id=body.request_id,
            request_hash=fingerprint,
            artifact_id=version.artifact_id,
            version_id=version.id,
        )
    )
    result = version_result(version)
    await db.commit()
    return result, selected is None
