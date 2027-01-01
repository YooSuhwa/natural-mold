"""What the reference tools may see: the runner's own conversations with this agent.

Every call checks the scope again and whether the feature is still on for this user, so a
conversation that was archived, moved to another agent or switched off stops being found.
Reading goes through the resource-context resolver the user's own attachments use, which
also leaves refused turns out.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from datetime import datetime

from sqlalchemy import ColumnElement, case, func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.authz.conversation_agent_checks import require_agent_run
from app.authz.org_context import OrgContext
from app.authz.private_actor import require_private_actor
from app.authz.run_agent_loader import run_agent_scope_predicate
from app.authz.run_decisions import fresh_run_decision_scope
from app.authz.scoping import private_scope_predicate
from app.conversation_gate.decisions import GateReason, GateRejected
from app.exceptions import AppError
from app.feature_settings import CHAT_PAST_CONVERSATIONS, effective_setting
from app.guardrails.conversation_copies import protected_conversations
from app.models.agent import Agent
from app.models.conversation import Conversation
from app.models.conversation_artifact import ArtifactVersion, ConversationArtifact
from app.models.conversation_run import ConversationRun
from app.schemas.chat_resource_context import (
    ChatResourceContextRequest,
    ChatResourceReference,
    FrozenChatResource,
)
from app.services.chat_resource_context import UNTITLED_CONVERSATION, ChatResourceContextResolver
from app.services.chat_resource_context_errors import (
    ResourceContextLimitError,
    ResourceContextNotFoundError,
)
from app.services.chat_resource_context_sources import ResourceContextScope

MAX_RESULTS = 20


class ReferenceUnavailable(LookupError):
    """Not found, out of reach, or the feature is off: the caller cannot tell which."""


@dataclass(frozen=True, slots=True)
class ReferenceScope:
    """Who is asking (from the run, never from the model) and from which conversation."""

    context: OrgContext
    agent_id: uuid.UUID
    conversation_id: uuid.UUID
    pinned_chats: tuple[uuid.UUID, ...] | None = None
    pinned_files: tuple[uuid.UUID, ...] | None = None
    stamps: tuple[tuple[str, str], ...] = ()
    run_id: uuid.UUID | None = None


@dataclass(frozen=True, slots=True)
class ConversationHit:
    id: uuid.UUID
    title: str
    updated_at: datetime


@dataclass(frozen=True, slots=True)
class ArtifactHit:
    id: uuid.UUID
    name: str
    path: str
    conversation_id: uuid.UUID
    updated_at: datetime


def _like(term: str) -> str:
    escaped = term.lower().replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
    return f"%{escaped}%"


def _ordinary(scope: ReferenceScope) -> tuple[ColumnElement[bool], ...]:
    """Ordinary conversations of this owner with this agent, in this organization.

    ``source == "ui"`` leaves out side chats and the hidden rooms of independent work.
    """
    return (
        Conversation.agent_id == scope.agent_id,
        Conversation.source == "ui",
        Conversation.agent_lifecycle_state == "active",
        private_scope_predicate(Conversation, scope.context),
    )


def _in_reach(scope: ReferenceScope) -> tuple[ColumnElement[bool], ...]:
    return (
        *_ordinary(scope),
        *(
            (
                Conversation.id.in_(scope.pinned_chats),
                Conversation.memory_external_content_at.is_(None),
            )
            if scope.pinned_chats is not None
            else ()
        ),
        Conversation.id != scope.conversation_id,
        ~select(ConversationRun.id)
        .where(
            ConversationRun.conversation_id == Conversation.id, ConversationRun.is_active.is_(True)
        )
        .exists(),
    )


def _files(scope: ReferenceScope) -> tuple[ColumnElement[bool], ...]:
    return (
        *_in_reach(scope),
        *(
            (ConversationArtifact.id.in_(scope.pinned_files),)
            if scope.pinned_files is not None
            else ()
        ),
        *_ready_files(scope),
    )


def _ready_files(scope: ReferenceScope) -> tuple[ColumnElement[bool], ...]:
    version = (
        select(ArtifactVersion.id)
        .where(
            ArtifactVersion.artifact_id == ConversationArtifact.id,
            or_(
                ConversationArtifact.current_version_id.is_(None),
                ArtifactVersion.id == ConversationArtifact.current_version_id,
            ),
        )
        .exists()
    )
    return (
        Conversation.id.not_in(protected_conversations(scope.context.tenant_id)),
        ConversationArtifact.conversation_id == Conversation.id,
        ConversationArtifact.status == "ready",
        ConversationArtifact.agent_id == scope.agent_id,
        private_scope_predicate(ConversationArtifact, scope.context),
        version,
    )


async def pin_references(db: AsyncSession, scope: ReferenceScope) -> ReferenceScope:
    from app.conversation_reference.lineage import capture

    return await capture(db, scope)


def visible_title(context: OrgContext) -> ColumnElement[str]:
    """A title safe to copy into another conversation, including during an unchecked run."""
    return case(
        (
            Conversation.id.in_(protected_conversations(context.tenant_id)),
            UNTITLED_CONVERSATION,
        ),
        else_=func.coalesce(Conversation.title, ""),
    ).label("title")


async def message_target(
    db: AsyncSession, scope: ReferenceScope, conversation_id: uuid.UUID
) -> str | None:
    """The title of a conversation the runner's agent may send a request to, or ``None``.

    The same reach as what it can find: an ordinary conversation of this owner with this
    agent, other than the one it is in. Unlike reading, the target may be working.
    """
    return await db.scalar(
        select(visible_title(scope.context)).where(
            Conversation.id == conversation_id,
            Conversation.id != scope.conversation_id,
            *_ordinary(scope),
            select(Conversation.id)
            .where(Conversation.id == scope.conversation_id, *_ordinary(scope))
            .correlate(None)
            .exists(),
        )
    )


async def _require_on(db: AsyncSession, scope: ReferenceScope) -> None:
    """The runner is still an active member and the feature is still on for them."""
    try:
        await require_private_actor(db, scope.context)
        origin = await db.scalar(
            select(Conversation.id)
            .join(Agent, Agent.id == Conversation.agent_id)
            .where(
                *_ordinary(scope),
                Conversation.id == scope.conversation_id,
                Agent.archived_at.is_(None),
                run_agent_scope_predicate(scope.context),
            )
        )
        if origin is None:
            raise ReferenceUnavailable
        with fresh_run_decision_scope(consistency="HIGHER_CONSISTENCY"):
            await require_agent_run(scope.context, scope.agent_id)
    except AppError as exc:
        if exc.status >= 500:
            raise GateRejected(GateReason.STALE_POLICY) from exc
        raise ReferenceUnavailable from None
    if (await effective_setting(db, CHAT_PAST_CONVERSATIONS, scope.context)).value is not True:
        raise ReferenceUnavailable


async def search_conversations(
    db: AsyncSession, scope: ReferenceScope, query: str, *, limit: int = 10
) -> list[ConversationHit]:
    """Earlier conversations whose title contains ``query`` (titles only, newest first)."""
    from app.conversation_reference.lineage import current

    await _require_on(db, scope)
    scope = await current(db, scope)
    filters = list(_in_reach(scope))
    title = visible_title(scope.context)
    term = query.strip()
    if term:
        filters.append(func.lower(title).like(_like(term), escape="\\"))
    rows = await db.execute(
        select(Conversation.id, title, Conversation.last_activity_at)
        .where(*filters)
        .order_by(Conversation.last_activity_at.desc(), Conversation.id.desc())
        .limit(max(1, min(limit, MAX_RESULTS)))
    )
    return [ConversationHit(row.id, row.title or "", row.last_activity_at) for row in rows]


async def list_artifacts(
    db: AsyncSession,
    scope: ReferenceScope,
    *,
    query: str = "",
    conversation_id: uuid.UUID | None = None,
    limit: int = 10,
) -> list[ArtifactHit]:
    """Files those conversations produced, by name or path (newest first)."""
    from app.conversation_reference.lineage import current

    await _require_on(db, scope)
    scope = await current(db, scope)
    filters = list(_files(scope))
    if conversation_id is not None:
        filters.append(Conversation.id == conversation_id)
    term = query.strip()
    if term:
        pattern = _like(term)
        filters.append(
            or_(
                func.lower(ConversationArtifact.display_name).like(pattern, escape="\\"),
                func.lower(ConversationArtifact.logical_path).like(pattern, escape="\\"),
            )
        )
    rows = await db.execute(
        select(
            ConversationArtifact.id,
            ConversationArtifact.display_name,
            ConversationArtifact.logical_path,
            ConversationArtifact.conversation_id,
            ConversationArtifact.updated_at,
        )
        .where(*filters)
        .order_by(ConversationArtifact.updated_at.desc(), ConversationArtifact.id.desc())
        .limit(max(1, min(limit, MAX_RESULTS)))
    )
    return [ArtifactHit(*row) for row in rows]


async def _resolve(
    db: AsyncSession,
    scope: ReferenceScope,
    reference: ChatResourceReference,
    *,
    require_refusal_record: bool = False,
) -> FrozenChatResource:
    resolver = ChatResourceContextResolver(
        db, ResourceContextScope(scope.context, scope.agent_id, scope.conversation_id)
    )
    try:
        frozen = await resolver.resolve(
            ChatResourceContextRequest(resources=[reference]),
            require_refusal_record=require_refusal_record,
        )
    except (ResourceContextNotFoundError, ResourceContextLimitError, AppError):
        raise ReferenceUnavailable from None
    return frozen.resources[0]


async def read_conversation(
    db: AsyncSession, scope: ReferenceScope, conversation_id: uuid.UUID
) -> FrozenChatResource:
    """The conversation's transcript on its current branch, without refused turns."""
    from app.conversation_reference.lineage import current

    await _require_on(db, scope)
    scope = await current(db, scope)
    permitted = select(Conversation.id.in_(protected_conversations(scope.context.tenant_id))).where(
        *_in_reach(scope), Conversation.id == conversation_id
    )
    protected = await db.scalar(permitted)
    if protected is None:
        raise ReferenceUnavailable
    frozen = await _resolve(
        db,
        scope,
        ChatResourceReference(kind="conversation", id=conversation_id),
        require_refusal_record=protected,
    )
    if await db.scalar(permitted) != protected or (
        scope.pinned_chats is not None
        and conversation_id not in ((await current(db, scope)).pinned_chats or ())
    ):
        raise ReferenceUnavailable
    return frozen


async def read_artifact(
    db: AsyncSession, scope: ReferenceScope, artifact_id: uuid.UUID
) -> FrozenChatResource:
    """The current version of a file one of those conversations produced."""
    from app.conversation_reference.lineage import capture, current

    await _require_on(db, scope)
    scope = await current(db, scope)
    permitted = select(ConversationArtifact.id).where(
        *_files(scope), ConversationArtifact.id == artifact_id
    )
    if await db.scalar(permitted) is None:
        raise ReferenceUnavailable
    frozen = await _resolve(db, scope, ChatResourceReference(kind="artifact", id=artifact_id))
    if await db.scalar(permitted) is None or (
        scope.pinned_files is not None
        and artifact_id
        not in (
            (await capture(db, scope, verify=frozenset({"file/" + str(artifact_id)}))).pinned_files
            or ()
        )
    ):
        raise ReferenceUnavailable
    return frozen
