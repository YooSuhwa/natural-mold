from __future__ import annotations

import hashlib
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import Final

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from starlette.concurrency import run_in_threadpool

from app.authz.artifact_scope import readable_artifact_predicate
from app.authz.attachment_scope import load_private_attachment
from app.authz.conversation_scope import readable_conversation
from app.authz.org_context import OrgContext
from app.authz.resource_context_scope import authorize_context_skill
from app.authz.scoping import private_scope_predicate
from app.models.agent import Agent
from app.models.conversation import Conversation
from app.models.conversation_artifact import ArtifactVersion, ConversationArtifact
from app.models.skill import AgentSkillLink, Skill
from app.schemas.chat_resource_context import ChatResourceReference
from app.services.artifact_storage import ArtifactStorageBackend
from app.services.chat_resource_context_errors import ResourceContextNotFoundError
from app.storage.paths import ForeignTenantPathError, resolve_company_data_path, upload_file_path

_TEXTUAL_MIME_EXACT: Final = {"application/json", "application/xml"}


@dataclass(frozen=True, slots=True)
class ResourceContextScope:
    context: OrgContext
    agent_id: uuid.UUID
    conversation_id: uuid.UUID

    @property
    def user_id(self) -> uuid.UUID:
        return self.context.user_id


@dataclass(frozen=True, slots=True)
class LoadedResource:
    reference: ChatResourceReference
    resolved_label: str
    mime_type: str
    source_version: str
    content_sha256: str
    path: Path | None
    binary_size: int | None = None
    source_conversation: uuid.UUID | None = None
    description: str | None = None


@dataclass(frozen=True, slots=True)
class ArtifactSourceRequest:
    reference: ChatResourceReference
    storage: ArtifactStorageBackend


def is_textual_mime(mime_type: str) -> bool:
    normalized = mime_type.split(";", 1)[0].strip().lower()
    return normalized.startswith("text/") or normalized in _TEXTUAL_MIME_EXACT


async def load_file_source(
    db: AsyncSession,
    scope: ResourceContextScope,
    reference: ChatResourceReference,
) -> LoadedResource:
    attachment = await load_private_attachment(db, reference.id, scope.context)
    if attachment is None or attachment.conversation_id is None:
        raise ResourceContextNotFoundError()
    try:
        path = upload_file_path(attachment.storage_path, attachment.tenant_id)
    except ForeignTenantPathError:
        raise ResourceContextNotFoundError() from None
    if not await run_in_threadpool(path.is_file):
        raise ResourceContextNotFoundError()
    digest = await run_in_threadpool(_sha256_path, path)
    if attachment.content_sha256 and attachment.content_sha256 != digest:
        raise ResourceContextNotFoundError()
    return LoadedResource(
        reference=reference,
        resolved_label=attachment.filename,
        mime_type=attachment.mime_type,
        source_version=f"sha256:{digest}",
        content_sha256=digest,
        path=path if is_textual_mime(attachment.mime_type) else None,
        binary_size=attachment.size_bytes,
        source_conversation=attachment.conversation_id,
    )


async def load_artifact_source(
    db: AsyncSession,
    scope: ResourceContextScope,
    request: ArtifactSourceRequest,
) -> LoadedResource:
    reference = request.reference
    artifact = await db.scalar(
        select(ConversationArtifact)
        .where(
            ConversationArtifact.id == reference.id,
            await readable_artifact_predicate(
                db, scope.context, ConversationArtifact.id == reference.id
            ),
            ConversationArtifact.status == "ready",
        )
        .execution_options(populate_existing=True, autoflush=False)
    )
    if artifact is None:
        raise ResourceContextNotFoundError()
    version = await _artifact_version(db, artifact, reference.version_id)
    if reference.annotations and reference.annotations.version_number != version.version_number:
        raise ResourceContextNotFoundError()
    try:
        path = await request.storage.local_path(
            object_key=version.object_key, tenant_id=artifact.tenant_id
        )
    except (FileNotFoundError, ValueError) as exc:
        raise ResourceContextNotFoundError() from exc
    exact_reference = reference.model_copy(update={"version_id": version.id})
    return LoadedResource(
        reference=exact_reference,
        resolved_label=version.original_filename,
        mime_type=version.media_type(artifact),
        source_version=f"artifact-version:{version.id}",
        content_sha256=version.sha256,
        path=path if is_textual_mime(version.media_type(artifact)) else None,
        binary_size=version.size_bytes,
        source_conversation=artifact.conversation_id,
    )


async def load_skill_source(
    db: AsyncSession,
    scope: ResourceContextScope,
    reference: ChatResourceReference,
) -> LoadedResource:
    skill = await db.scalar(
        select(Skill)
        .join(AgentSkillLink, AgentSkillLink.skill_id == Skill.id)
        .where(
            Skill.id == reference.id,
            private_scope_predicate(Skill, scope.context),
            AgentSkillLink.agent_id == scope.agent_id,
        )
        .execution_options(autoflush=False, populate_existing=True)
    )
    skill = await authorize_context_skill(
        db, scope.context, scope.agent_id, reference.id, legacy=skill
    )
    if skill is not None:
        from app.skills.intake.evidence import verify

        await verify(db, scope.context, skill)
        managed = await db.scalar(select(Agent.is_moldy_managed).where(Agent.id == scope.agent_id))
        if managed is None:
            raise ResourceContextNotFoundError()
        if managed:
            return await _description(db, scope, reference, skill)
    path = _skill_entry_path(skill)
    if skill is None or path is None or not await run_in_threadpool(path.is_file):
        raise ResourceContextNotFoundError()
    digest = skill.content_hash or await run_in_threadpool(_sha256_path, path)
    source_version = (
        f"skill-revision:{skill.current_revision_id}"
        if skill.current_revision_id is not None
        else f"sha256:{digest}"
    )
    return LoadedResource(
        reference=reference,
        resolved_label=skill.name,
        mime_type="text/markdown",
        source_version=source_version,
        content_sha256=digest,
        path=path,
    )


async def _description(
    db: AsyncSession, scope: ResourceContextScope, reference: ChatResourceReference, skill: Skill
) -> LoadedResource:
    from app.authz.moldy_references import reference_pin
    from app.conversation_gate.ingress import inspect_text
    from app.conversation_gate.policy import read_private_text_policy
    from app.schemas.chat_resource_context import MAX_RESOURCE_CONTEXT_ITEM_BYTES
    from app.services.chat_resource_context_errors import ResourceContextLimitError

    pin = await reference_pin(db, scope.context, scope.agent_id, scope.conversation_id, skill.id)
    if not pin or not (skill.description or "").strip():
        raise ResourceContextNotFoundError()
    policy = await read_private_text_policy(db, scope.context.tenant_id)
    label = await inspect_text(policy, skill.name, direction="egress")
    description = await inspect_text(policy, skill.description or "", direction="egress")
    size = len(description.encode())
    if size > MAX_RESOURCE_CONTEXT_ITEM_BYTES:
        raise ResourceContextLimitError(size, MAX_RESOURCE_CONTEXT_ITEM_BYTES)
    revision = skill.current_revision_id or skill.content_hash
    digest = hashlib.sha256(description.encode()).hexdigest()
    return LoadedResource(
        reference=reference,
        resolved_label=label,
        mime_type="text/plain",
        source_version=f"skill-description:{pin}:{revision}:{digest}",
        content_sha256=digest,
        path=None,
        description=description,
    )


async def owned_conversation(
    db: AsyncSession,
    scope: ResourceContextScope,
    conversation_id: uuid.UUID,
) -> Conversation:
    conversation = await db.scalar(
        select(Conversation)
        .where(
            Conversation.id == conversation_id, private_scope_predicate(Conversation, scope.context)
        )
        .execution_options(autoflush=False, populate_existing=True)
    )
    conversation = await readable_conversation(db, conversation, scope.context)
    if conversation is None:
        raise ResourceContextNotFoundError()
    return conversation


async def _artifact_version(
    db: AsyncSession,
    artifact: ConversationArtifact,
    requested_version_id: uuid.UUID | None,
) -> ArtifactVersion:
    version_id = requested_version_id or artifact.current_version_id
    version = (
        await db.scalar(
            select(ArtifactVersion)
            .where(ArtifactVersion.id == version_id, ArtifactVersion.artifact_id == artifact.id)
            .execution_options(populate_existing=True, autoflush=False)
        )
        if version_id is not None
        else None
    )
    if version is None and requested_version_id is None:
        version = await db.scalar(
            select(ArtifactVersion)
            .where(ArtifactVersion.artifact_id == artifact.id)
            .order_by(ArtifactVersion.version_number.desc())
            .limit(1)
            .execution_options(autoflush=False, populate_existing=True)
        )
    if version is None or version.artifact_id != artifact.id:
        raise ResourceContextNotFoundError()
    return version


def _skill_entry_path(skill: Skill | None) -> Path | None:
    if skill is None or skill.storage_path is None:
        return None
    try:
        root = resolve_company_data_path(skill.storage_path, skill.tenant_id)
    except ForeignTenantPathError:
        return None
    return root / "SKILL.md" if skill.kind == "package" else root


def _sha256_path(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as file_obj:
        for chunk in iter(lambda: file_obj.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


__all__ = [
    "ArtifactSourceRequest",
    "LoadedResource",
    "ResourceContextScope",
    "is_textual_mime",
    "load_artifact_source",
    "load_file_source",
    "load_skill_source",
    "owned_conversation",
]
