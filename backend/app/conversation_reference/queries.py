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

from sqlalchemy import ColumnElement, func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.authz.org_context import OrgContext
from app.authz.private_actor import require_private_actor
from app.authz.scoping import private_scope_predicate
from app.exceptions import AppError
from app.feature_settings import CHAT_PAST_CONVERSATIONS, effective_setting
from app.models.conversation import Conversation
from app.models.conversation_artifact import ConversationArtifact
from app.schemas.chat_resource_context import (
    ChatResourceContextRequest,
    ChatResourceReference,
    FrozenChatResource,
)
from app.services.chat_resource_context import ChatResourceContextResolver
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


def _in_reach(scope: ReferenceScope) -> tuple[ColumnElement[bool], ...]:
    """Ordinary conversations of this owner with this agent, in this organization.

    ``source == "ui"`` leaves out side chats and the hidden rooms of independent work.
    """
    return (
        Conversation.agent_id == scope.agent_id,
        Conversation.source == "ui",
        private_scope_predicate(Conversation, scope.context),
    )


async def _require_on(db: AsyncSession, scope: ReferenceScope) -> None:
    """The runner is still an active member and the feature is still on for them."""
    try:
        await require_private_actor(db, scope.context)
    except AppError:
        raise ReferenceUnavailable from None
    if (await effective_setting(db, CHAT_PAST_CONVERSATIONS, scope.context)).value is not True:
        raise ReferenceUnavailable


async def search_conversations(
    db: AsyncSession, scope: ReferenceScope, query: str, *, limit: int = 10
) -> list[ConversationHit]:
    """Earlier conversations whose title contains ``query`` (titles only, newest first)."""
    await _require_on(db, scope)
    filters = [*_in_reach(scope), Conversation.id != scope.conversation_id]
    term = query.strip()
    if term:
        filters.append(
            func.lower(func.coalesce(Conversation.title, "")).like(_like(term), escape="\\")
        )
    rows = await db.execute(
        select(Conversation.id, Conversation.title, Conversation.updated_at)
        .where(*filters)
        .order_by(Conversation.updated_at.desc(), Conversation.id.desc())
        .limit(max(1, min(limit, MAX_RESULTS)))
    )
    return [ConversationHit(row.id, row.title or "", row.updated_at) for row in rows]


async def list_artifacts(
    db: AsyncSession,
    scope: ReferenceScope,
    *,
    query: str = "",
    conversation_id: uuid.UUID | None = None,
    limit: int = 10,
) -> list[ArtifactHit]:
    """Files those conversations produced, by name or path (newest first)."""
    await _require_on(db, scope)
    filters = [
        *_in_reach(scope),
        ConversationArtifact.conversation_id == Conversation.id,
        ConversationArtifact.status == "ready",
        # The owner's own files: what others shared with them is theirs to attach by hand.
        private_scope_predicate(ConversationArtifact, scope.context),
    ]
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
    db: AsyncSession, scope: ReferenceScope, reference: ChatResourceReference
) -> FrozenChatResource:
    resolver = ChatResourceContextResolver(
        db, ResourceContextScope(scope.context, scope.agent_id, scope.conversation_id)
    )
    try:
        frozen = await resolver.resolve(ChatResourceContextRequest(resources=[reference]))
    except (ResourceContextNotFoundError, ResourceContextLimitError, AppError):
        raise ReferenceUnavailable from None
    return frozen.resources[0]


async def read_conversation(
    db: AsyncSession, scope: ReferenceScope, conversation_id: uuid.UUID
) -> FrozenChatResource:
    """The conversation's transcript on its current branch, without refused turns."""
    await _require_on(db, scope)
    found = await db.scalar(
        select(Conversation.id).where(*_in_reach(scope), Conversation.id == conversation_id)
    )
    if found is None:
        raise ReferenceUnavailable
    return await _resolve(db, scope, ChatResourceReference(kind="conversation", id=found))


async def read_artifact(
    db: AsyncSession, scope: ReferenceScope, artifact_id: uuid.UUID
) -> FrozenChatResource:
    """The current version of a file one of those conversations produced."""
    await _require_on(db, scope)
    found = await db.scalar(
        select(ConversationArtifact.id).where(
            *_in_reach(scope),
            ConversationArtifact.conversation_id == Conversation.id,
            ConversationArtifact.id == artifact_id,
            ConversationArtifact.status == "ready",
            private_scope_predicate(ConversationArtifact, scope.context),
        )
    )
    if found is None:
        raise ReferenceUnavailable
    return await _resolve(db, scope, ChatResourceReference(kind="artifact", id=found))
