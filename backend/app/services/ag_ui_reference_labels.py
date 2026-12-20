"""Rebuild main-chat display names from private, receipted root inputs."""

import re
import unicodedata
from collections import defaultdict
from collections.abc import Collection
from itertools import batched
from uuid import UUID

from pydantic import ValidationError
from sqlalchemy import case, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.agent_runtime.moldy_platform import NAME
from app.agent_runtime.protocol_redaction import redact_protocol_data
from app.authz.artifact_scope import readable_artifact_predicate
from app.authz.attachment_scope import private_attachment_predicate
from app.authz.conversation_agent_checks import require_agent_run
from app.authz.conversation_input_scope import owned_input_predicate
from app.authz.moldy_references import reference_target
from app.authz.org_context import OrgContext
from app.authz.published_conversation import PublishedConversationContext
from app.authz.scoping import private_scope_predicate
from app.conversation_gate.metadata import VisibleTitles
from app.conversation_gate.policy import read_private_text_policy
from app.exceptions import AppError
from app.feature_settings import user_history_permitted
from app.models.conversation import Conversation
from app.models.conversation_artifact import ArtifactVersion, ConversationArtifact
from app.models.conversation_run import ConversationRun
from app.models.conversation_run_input import ConversationRunInput
from app.models.message_attachment import MessageAttachment
from app.models.moldy import MoldyContext
from app.schemas.ag_ui_snapshot import AgUiSnapshot, SnapshotReferenceLabel
from app.schemas.chat_resource_context import (
    INTERNAL_RESOURCE_CONTEXT_KEY,
    ChatResourceReference,
    FrozenChatResourceContext,
)
from app.schemas.moldy import MainContext
from app.services.chat_resource_context_errors import (
    ResourceContextLimitError,
    ResourceContextNotFoundError,
)
from app.services.chat_resource_context_sources import ResourceContextScope, load_skill_source
from app.services.moldy_context import resolve_main_target

_UNSAFE = re.compile(
    r"[/\\@<>]|www\.|[a-z][a-z0-9+.-]*:|[\da-f]{8}-[\da-f]{4}-|[\da-f]{24,}|(?:\d[ .-]?){9}", re.I
)


def _sources(scope: ResourceContextScope):
    return select(Conversation.id).where(
        private_scope_predicate(Conversation, scope.context),
        Conversation.source == "ui",
        Conversation.agent_lifecycle_state == "active",
        ~select(MoldyContext.id)
        .where(
            MoldyContext.execution_conversation_id == Conversation.id,
            Conversation.id != scope.conversation_id,
        )
        .exists(),
    )


async def _current_names(
    db: AsyncSession, scope: ResourceContextScope, inputs: dict[UUID, FrozenChatResourceContext]
):
    refs = [r for f in inputs.values() for r in f.resources]
    ctx = scope.context
    sources = _sources(scope)
    files = {}
    for page in batched({r.id for r in refs if r.kind == "file"}, 256):
        rows = await db.execute(
            select(
                MessageAttachment.id,
                MessageAttachment.filename,
                MessageAttachment.conversation_id,
                MessageAttachment.content_sha256,
            ).where(
                MessageAttachment.id.in_(page),
                private_attachment_predicate(ctx),
                MessageAttachment.conversation_id.in_(sources),
            )
        )
        files.update({row.id: row for row in rows})
    versions = {}
    for page in batched({r.version_id for r in refs if r.kind == "artifact" and r.version_id}, 256):
        rows = await db.execute(
            select(
                ArtifactVersion.id,
                ArtifactVersion.artifact_id,
                ArtifactVersion.original_filename,
                ArtifactVersion.version_number,
                ArtifactVersion.sha256,
                ConversationArtifact.conversation_id,
            )
            .join(ConversationArtifact, ConversationArtifact.id == ArtifactVersion.artifact_id)
            .where(
                ArtifactVersion.id.in_(page),
                ConversationArtifact.status == "ready",
                ConversationArtifact.conversation_id.in_(sources),
                await readable_artifact_predicate(
                    db, ctx, ConversationArtifact.conversation_id.in_(sources)
                ),
            )
        )
        versions.update({row.id: row for row in rows})
    titles = {}
    chats = {
        r.id
        for r in refs
        if r.kind == "conversation" and not r.message_id and r.id != scope.conversation_id
    }
    if chats and await user_history_permitted(db, ctx):
        for page in batched(chats, 256):
            titles.update(
                (
                    await db.execute(
                        select(Conversation.id, Conversation.title).where(
                            Conversation.id.in_(page), Conversation.id.in_(sources)
                        )
                    )
                )
                .tuples()
                .all()
            )
    skills = {}
    for sid in {r.id for r in refs if r.kind == "skill"}:
        try:
            source = await load_skill_source(db, scope, ChatResourceReference(kind="skill", id=sid))
        except (AppError, ResourceContextLimitError, ResourceContextNotFoundError):
            continue
        if source.description:
            skills[sid] = source
    for key, r in ((key, r) for key, f in inputs.items() for r in f.resources):
        version = None
        name = None
        if r.kind == "file" and (file := files.get(r.id)):
            if file.conversation_id == r.source_conversation and file.content_sha256 in (
                None,
                r.content_sha256,
            ):
                name = file.filename
        elif r.kind == "artifact" and r.version_id and (doc := versions.get(r.version_id)):
            if (doc.artifact_id, doc.sha256, doc.conversation_id) == (
                r.id,
                r.content_sha256,
                r.source_conversation,
            ):
                name, version = doc.original_filename, doc.version_number
        elif r.kind == "conversation" and not r.message_id:
            name = titles.get(r.id)
        elif (
            r.kind == "skill"
            and (skill := skills.get(r.id))
            and skill.source_version == r.source_version
        ):
            name = skill.resolved_label
        if (
            name
            and name == r.resolved_label
            and len(name) <= 255
            and (version is None or version > 0)
        ):
            origin = r.id if r.kind == "conversation" else r.source_conversation
            yield key, origin, SnapshotReferenceLabel(kind=r.kind, label=name, version=version)


async def current_reference_context(
    db: AsyncSession, ctx: OrgContext, conversation: Conversation
) -> MainContext | None:
    cid = conversation.id
    agent = conversation.agent_id
    if not agent or isinstance(ctx, PublishedConversationContext):
        return None
    target = await reference_target(db, ctx, cid)
    if not target or target[0] != agent:
        return None
    await require_agent_run(ctx, agent)
    current = await db.scalar(
        select(MoldyContext)
        .where(
            private_scope_predicate(MoldyContext, ctx),
            MoldyContext.execution_conversation_id == cid,
            MoldyContext.purpose == "main",
            MoldyContext.active.is_(True),
        )
        .execution_options(populate_existing=True)
    )
    if not current or current.checkpoint_id != conversation.active_branch_checkpoint_id:
        return None
    return MainContext.model_validate(current, from_attributes=True)


async def visible_reference_label(
    raw: str, checked: VisibleTitles, secrets: Collection[str]
) -> bool:
    return not (
        not raw.strip()
        or _UNSAFE.search(unicodedata.normalize("NFKC", raw))
        or any(unicodedata.category(c).startswith("C") for c in raw)
        or redact_protocol_data("messages", raw, secret_values=secrets) != raw
        or await checked.title(raw) != raw
    )


async def restore_labels(
    db: AsyncSession,
    ctx: OrgContext,
    conversation: Conversation,
    snapshot: AgUiSnapshot,
    proven: dict[UUID, ConversationRun],
    secrets: Collection[str],
) -> None:
    if not conversation.agent_id or isinstance(ctx, PublishedConversationContext):
        return
    roots = {
        m.id for m in snapshot.messages if m.role == "user" and not m.name and not m.subagent_run_id
    }
    links = {
        entry.message_id: entry
        for entry in snapshot.message_links
        if entry.message_id in roots and not entry.subagent_run_id and not entry.parent_tool_call_id
    }
    ids = {
        key
        for key, run in proven.items()
        if run.source == "chat"
        and (run.metadata_json or {}).get(NAME)
        and (run.metadata_json or {}).get("queue_input_id") == str(key)
        and (link := links.get(str(key)))
        and link.physical_run_id == str(run.id)
    }
    if not ids:
        return
    agent = conversation.agent_id
    cid = conversation.id
    queued = ConversationRunInput
    inputs = {}
    for page in batched(ids, 256):
        rows = await db.execute(
            select(
                queued.id, queued.run_id, queued.input_payload[INTERNAL_RESOURCE_CONTEXT_KEY]
            ).where(
                queued.id.in_(page),
                queued.conversation_id == cid,
                queued.agent_id == agent,
                owned_input_predicate(ctx),
                queued.status == "claimed",
                queued.source == "chat",
            )
        )
        for key, rid, raw in rows:
            if raw and proven[key].id == rid:
                try:
                    inputs[key] = FrozenChatResourceContext.model_validate(raw)
                except ValidationError:
                    continue
    if not inputs:
        return
    try:
        active = await current_reference_context(db, ctx, conversation)
        if not active:
            return
        marker = active.model_dump(mode="json")
        inputs = {
            key: f
            for key, f in inputs.items()
            if (proven[key].metadata_json or {}).get(NAME) == marker
        }
        if not inputs:
            return
        policy = await read_private_text_policy(db, ctx.tenant_id)
        checked = VisibleTitles(policy)
        scope = ResourceContextScope(ctx, agent, cid)
        checked_labels: list[tuple[UUID, UUID | None, SnapshotReferenceLabel]] = []
        async for key, origin, item in _current_names(db, scope, inputs):
            raw = item.label
            if not await visible_reference_label(raw, checked, secrets):
                continue
            checked_labels.append((key, origin, item))

        origins = {origin for _, origin, _ in checked_labels if origin}
        titles = {
            origin for _, origin, item in checked_labels if item.kind == "conversation" and origin
        }
        if titles and not await user_history_permitted(db, ctx):
            titles.clear()
        current_titles: dict[UUID, str | None] = {}
        for page in batched(origins, 256):
            title = case((Conversation.id.in_(titles.intersection(page)), Conversation.title))
            rows = await db.execute(
                _sources(scope).add_columns(title).where(Conversation.id.in_(page))
            )
            current_titles.update(rows.tuples().all())
        if policy.version != (await read_private_text_policy(db, ctx.tenant_id)).version:
            return
        await resolve_main_target(db, ctx, cid, active)
        result: dict[UUID, list[SnapshotReferenceLabel]] = defaultdict(list)
        for key, origin, item in checked_labels:
            if item.kind != "skill" and (origin is None or origin not in current_titles):
                continue
            if item.kind == "conversation" and (
                origin is None or current_titles[origin] != item.label
            ):
                continue
            result[key].append(item)
        for key, labels in result.items():
            links[str(key)].reference_labels = labels
    except AppError:
        return
