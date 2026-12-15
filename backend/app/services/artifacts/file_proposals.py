"""Validate whole-file user edits before staging them in the existing review flow."""

import asyncio
import hashlib
import uuid
from datetime import timedelta

from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import undefer

from app.authz.org_context import OrgContext
from app.error_codes import file_not_found
from app.models.conversation_artifact import ArtifactProposal, ArtifactVersion, ConversationArtifact
from app.models.document_editing import DocumentEditSession
from app.schemas.document_editing import DirectEdit
from app.services.artifact_storage import get_artifact_storage_backend
from app.services.artifacts import edit_sessions, proposals


async def read_base(
    db: AsyncSession, artifact: ConversationArtifact, version_id: uuid.UUID, expected: str
) -> bytes:
    if artifact.current_version_id != version_id or artifact.sha256 != expected:
        raise HTTPException(409, "VERSION_CONFLICT")
    base = await proposals.version(db, artifact, version_id)
    if base.sha256 != expected or base.size_bytes != artifact.size_bytes:
        raise HTTPException(409, "VERSION_CONFLICT")
    return await read_verified_version(artifact, base, expected)


async def read_verified_version(
    artifact: ConversationArtifact, base: ArtifactVersion, expected: str
) -> bytes:
    if artifact.id != base.artifact_id or base.sha256 != expected:
        raise HTTPException(409, "VERSION_CONFLICT")
    try:
        path = await get_artifact_storage_backend().local_path(
            object_key=base.object_key, tenant_id=artifact.tenant_id
        )

        def read() -> bytes:
            with path.open("rb") as source:
                return source.read(base.size_bytes + 1)

        data = await asyncio.to_thread(read)
    except (OSError, ValueError) as exc:
        raise file_not_found() from exc
    if len(data) != base.size_bytes or hashlib.sha256(data).hexdigest() != expected:
        raise HTTPException(409, "SOURCE_CHANGED")
    return data


def check_text(data: bytes) -> tuple[bool, bool]:
    try:
        data.decode("utf-8")
    except UnicodeDecodeError:
        raise HTTPException(422, "INVALID_UTF8") from None
    lf = data.count(b"\n")
    cr = data.count(b"\r")
    if b"\0" in data or (cr and (cr != lf or data.count(b"\r\n") != cr)):
        raise HTTPException(422, "UNSUPPORTED_ENCODING")
    return data.startswith(b"\xef\xbb\xbf"), bool(cr)


def validate(before: bytes, after: bytes) -> dict:
    original = check_text(before)
    result = check_text(after)
    if original[0] != result[0] or (
        b"\n" in before and b"\n" in after and original[1] != result[1]
    ):
        raise HTTPException(422, "ENCODING_CHANGED")
    start = 0
    for a, b in zip(before.splitlines(), after.splitlines(), strict=False):
        if a != b:
            break
        start += 1
    return {
        "changed_from_line": start + 1,
        "original_lines": before.count(b"\n") + 1,
        "edited_lines": after.count(b"\n") + 1,
    }


async def check_session(
    db: AsyncSession,
    artifact: ConversationArtifact,
    session_id: uuid.UUID,
    base_id: uuid.UUID,
    build: str,
) -> None:
    session = await db.get(DocumentEditSession, session_id, with_for_update=True)
    if (
        not session
        or session.artifact_id != artifact.id
        or session.version_id != base_id
        or session.engine_build != build
        or session.expires_at <= proposals.now()
    ):
        raise HTTPException(410, "SESSION_CLOSED")


async def check_confirmation(
    db: AsyncSession, artifact: ConversationArtifact, row: ArtifactProposal
) -> None:
    details = row.validation or {}
    if details.get("operation") == "field_edit":
        from app.services.artifacts.structured_edits import engine

        if engine(artifact) != details["engine_build"]:
            raise HTTPException(409, "ENGINE_CHANGED")
        await read_base(db, artifact, row.base_version_id, details["base_sha256"])
        return
    if details.get("operation") != "direct_edit":
        return
    build = edit_sessions.check_format(artifact)
    await check_session(
        db, artifact, uuid.UUID(details["edit_session_id"]), row.base_version_id, build
    )
    await read_base(db, artifact, row.base_version_id, details["base_sha256"])


async def propose_file(
    db: AsyncSession, context: OrgContext, artifact_id: uuid.UUID, meta: DirectEdit, data: bytes
) -> dict:
    if len(data) > edit_sessions.TEXT_LIMIT:
        raise HTTPException(413, "DOCUMENT_TOO_LARGE")
    if hashlib.sha256(data).hexdigest() != meta.file_sha256:
        raise HTTPException(409, "FILE_DIGEST_MISMATCH")
    target = await proposals.destination(db, context, meta.target_conversation_id, lock=True)
    artifact = await proposals.source(db, context, artifact_id, lock=True)
    fingerprint = hashlib.sha256(meta.model_dump_json().encode()).hexdigest()
    existing = await db.scalar(
        select(ArtifactProposal)
        .options(undefer(ArtifactProposal.preview))
        .where(
            ArtifactProposal.target_id == target.id, ArtifactProposal.request_id == meta.request_id
        )
    )
    if existing:
        if existing.artifact_id != artifact_id or existing.request_hash != fingerprint:
            raise HTTPException(409, "REQUEST_CONFLICT")
        proposals.check_active(existing)
        return proposals.describe(existing)
    build = edit_sessions.check_format(artifact)
    await check_session(db, artifact, meta.session_id, meta.base_version_id, build)
    before = await read_base(db, artifact, meta.base_version_id, meta.base_sha256)
    if meta.file_sha256 == meta.base_sha256:
        return {"status": "unchanged", "base_version_id": meta.base_version_id}
    validation = await asyncio.to_thread(validate, before, data)
    row = ArtifactProposal(
        artifact_id=artifact_id,
        target_id=target.id,
        mode="edit",
        request_id=meta.request_id,
        base_version_id=meta.base_version_id,
        request_hash=fingerprint,
        digest=meta.file_sha256,
        preview=data,
        validation={
            **validation,
            "source_version_id": str(meta.base_version_id),
            "operation": meta.operation,
            "edit_session_id": str(meta.session_id),
            "base_sha256": meta.base_sha256,
            "engine_build": build,
        },
        expires_at=proposals.now() + timedelta(hours=2),
    )
    db.add(row)
    await db.flush()
    result = proposals.describe(row)
    await db.commit()
    return result
