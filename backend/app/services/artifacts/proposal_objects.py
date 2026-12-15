from __future__ import annotations

import asyncio
import hashlib
import tempfile
import uuid
from pathlib import Path

from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import settings
from app.models.conversation_artifact import ArtifactProposal, ArtifactVersion, ConversationArtifact
from app.services.artifact_storage import (
    StoredArtifactObject,
    artifact_object_key,
    get_artifact_storage_backend,
    open_verified_object,
)


def copy_id(row: ArtifactProposal) -> uuid.UUID:
    return uuid.uuid5(row.id, "artifact-copy")


def version_id(row: ArtifactProposal) -> uuid.UUID:
    return uuid.uuid5(row.id, "artifact-version")


def reserved_key(row: ArtifactProposal, artifact: ConversationArtifact, number: int) -> str:
    return artifact_object_key(
        conversation_id=row.target_id if row.mode == "copy" else artifact.conversation_id,
        artifact_id=copy_id(row) if row.mode == "copy" else artifact.id,
        version_number=number,
        display_name=artifact.display_name,
        tenant_id=artifact.tenant_id,
        object_version_id=version_id(row),
    )


def _digest(path: Path, key: str) -> str:
    with open_verified_object(path, key) as source:
        digest = hashlib.sha256()
        while block := source.read(128 * 1024):
            digest.update(block)
        return digest.hexdigest()


async def persist_preview(
    row: ArtifactProposal, artifact: ConversationArtifact, number: int, data: bytes
) -> StoredArtifactObject:
    return await persist_bytes(artifact, number, version_id(row), data, row.digest)


async def persist_bytes(
    artifact: ConversationArtifact, number: int, vid: uuid.UUID, data: bytes, digest: str
) -> StoredArtifactObject:
    storage = get_artifact_storage_backend()
    key = artifact_object_key(
        conversation_id=artifact.conversation_id,
        artifact_id=artifact.id,
        version_number=number,
        display_name=artifact.display_name,
        tenant_id=artifact.tenant_id,
        object_version_id=vid,
    )
    with tempfile.TemporaryDirectory() as private:
        path = Path(private) / "result"
        await asyncio.to_thread(path.write_bytes, data)
        try:
            stored = await storage.put_file(
                conversation_id=artifact.conversation_id,
                artifact_id=artifact.id,
                version_number=number,
                display_name=artifact.display_name,
                source_path=path,
                tenant_id=artifact.tenant_id,
                object_version_id=vid,
            )
        except FileExistsError:
            local = await storage.local_path(object_key=key, tenant_id=artifact.tenant_id)
            stored = StoredArtifactObject("local", None, key, local)
    if (
        stored.object_key != key
        or stored.path is None
        or await asyncio.to_thread(_digest, stored.path, key) != digest
    ):
        raise HTTPException(409, "PROPOSAL_OBJECT_MISMATCH")
    return stored


async def discard_preview(
    db: AsyncSession, row: ArtifactProposal, artifact: ConversationArtifact, base_number: int
) -> None:
    """The caller holds the proposal lock until cancellation or expiry commits."""
    if row.result:
        raise HTTPException(409, "Proposal committed")
    key = reserved_key(row, artifact, 1 if row.mode == "copy" else base_number + 1)
    try:
        path = await get_artifact_storage_backend().local_path(
            object_key=key, tenant_id=artifact.tenant_id
        )
    except FileNotFoundError:
        pass
    else:
        root = await asyncio.to_thread(Path(settings.artifact_storage_dir).resolve)
        if path != root / key:
            raise ValueError("Invalid reservation path")
        owner = await db.scalar(select(ArtifactVersion.id).where(ArtifactVersion.object_key == key))
        if owner is not None:
            raise HTTPException(409, "Proposal object in use")
        await asyncio.to_thread(path.unlink, missing_ok=True)
    row.preview = None
