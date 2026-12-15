"""Artifact content and storage access (BE-S8 split).

Text preview reads, download path resolution, and file hashing helpers on
top of the artifact storage backend.
"""

from __future__ import annotations

import asyncio
import hashlib
import uuid
from pathlib import Path

from fastapi.responses import Response
from sqlalchemy.ext.asyncio import AsyncSession

from app.authz.org_context import OrgContext
from app.config import settings
from app.models.conversation_artifact import ArtifactVersion, ConversationArtifact
from app.schemas.artifact import ArtifactSummary, ArtifactTextContent
from app.schemas.document_editing import MAX_EDIT_BYTES
from app.services.artifact_storage import (
    ArtifactStorageBackend,
    get_artifact_storage_backend,
    open_verified_object,
)
from app.services.artifacts.errors import ArtifactNotFoundError
from app.services.artifacts.library import _get_owned_artifact_with_version
from app.services.goal_sandbox_file_reads import hold_goal_sandbox_reads


async def read_artifact_text_content(
    db: AsyncSession,
    *,
    context: OrgContext,
    artifact_id: uuid.UUID | str,
    conversation_id: uuid.UUID | None = None,
    version_id: uuid.UUID | None = None,
    storage: ArtifactStorageBackend | None = None,
    max_bytes: int | None = None,
) -> ArtifactTextContent:
    artifact, version = await _get_owned_artifact_with_version(
        db,
        context=context,
        artifact_id=artifact_id,
        version_id=version_id,
        conversation_id=conversation_id,
    )
    storage = storage or get_artifact_storage_backend()
    path = await _storage_local_path(storage, version.object_key, artifact.tenant_id)
    max_bytes = max_bytes or settings.artifact_preview_max_text_bytes
    try:
        data = await asyncio.to_thread(_read_file_prefix, path, max_bytes + 1)
    except FileNotFoundError as exc:
        raise ArtifactNotFoundError("artifact object not found") from exc
    return ArtifactTextContent.from_prefix(
        data,
        max_bytes,
        mime_type=version.media_type(artifact),
        size_bytes=version.size_bytes,
    )


async def get_artifact_download_path(
    db: AsyncSession,
    *,
    context: OrgContext,
    artifact_id: uuid.UUID | str,
    conversation_id: uuid.UUID | None = None,
    version_id: uuid.UUID | None = None,
    storage: ArtifactStorageBackend | None = None,
) -> tuple[ConversationArtifact, ArtifactVersion, Path]:
    artifact, version = await _get_owned_artifact_with_version(
        db,
        context=context,
        artifact_id=artifact_id,
        version_id=version_id,
        conversation_id=conversation_id,
    )
    storage = storage or get_artifact_storage_backend()
    path = await _storage_local_path(storage, version.object_key, artifact.tenant_id)
    return artifact, version, path


def _read_file_prefix(path: Path, byte_count: int) -> bytes:
    with path.open("rb") as file_obj:
        return file_obj.read(byte_count)


async def hwpx_preview(
    context: OrgContext, summary: ArtifactSummary, path: Path, object_key: str
) -> Response | None:
    if summary.extension != "hwpx" or not 0 < summary.size_bytes <= MAX_EDIT_BYTES:
        return None
    from app.services.document_studio.hangul_layout import print_source

    def render() -> bytes:
        with open_verified_object(path, object_key) as source:
            data = source.read(summary.size_bytes + 1)
        if len(data) != summary.size_bytes or hashlib.sha256(data).hexdigest() != summary.sha256:
            raise ArtifactNotFoundError("artifact version mismatch")
        try:
            return print_source(data)
        except (ValueError, SyntaxError):
            return data

    async with hold_goal_sandbox_reads(context, summary.conversation_id):
        try:
            result = await asyncio.to_thread(render)
        except (OSError, ValueError) as exc:
            raise ArtifactNotFoundError("artifact not found") from exc
    return Response(
        result,
        media_type=summary.mime_type,
        headers={"Cache-Control": "private, no-store", "X-Content-Type-Options": "nosniff"},
    )


async def _storage_local_path(
    storage: ArtifactStorageBackend, object_key: str, tenant_id: uuid.UUID | None
) -> Path:
    try:
        return await storage.local_path(object_key=object_key, tenant_id=tenant_id)
    except (FileNotFoundError, ValueError) as exc:
        raise ArtifactNotFoundError("artifact object not found") from exc


async def _sha256_file(path: Path) -> str:
    return await asyncio.to_thread(_sha256_file_sync, path)


def _sha256_file_sync(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as file_obj:
        for chunk in iter(lambda: file_obj.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()
