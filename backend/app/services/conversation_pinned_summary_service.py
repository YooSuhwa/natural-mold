from __future__ import annotations

import hashlib
import uuid
from dataclasses import dataclass
from typing import Literal

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.agent_runtime.message_utils import parse_msg_id
from app.authz.conversation_scope import lock_private_conversation, require_private_conversation
from app.authz.org_context import OrgContext
from app.authz.scoping import private_scope_predicate
from app.exceptions import NotFoundError
from app.models.conversation import Conversation
from app.models.conversation_pinned_summary import ConversationPinnedSummary
from app.schemas.conversation_pinned_summary import (
    PINNED_SUMMARY_MAX_CHARS,
    PinnedConversationSummaryResponse,
    PinnedSummarySourceStatus,
)
from app.services.chat.message_membership import shown_messages
from app.team.context import require_derived_read

MessageRole = Literal["assistant", "user", "tool", "system"]


@dataclass(frozen=True, slots=True)
class SummarySource:
    message_id: str
    role: MessageRole
    text: str
    branch_checkpoint_id: str
    public_message_id: str | None = None


@dataclass(frozen=True, slots=True)
class PinSummaryTarget:
    conversation_id: uuid.UUID
    context: OrgContext
    message_id: str
    active_sources: tuple[SummarySource, ...]
    id_kind: Literal["source", "public"] = "source"


@dataclass(frozen=True, slots=True)
class InvalidPinnedSummarySourceError(Exception):
    reason: Literal["missing", "not_assistant", "empty"]


def _text_hash(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _bounded_snapshot(text: str) -> str:
    return text[:PINNED_SUMMARY_MAX_CHARS]


def _find_source(sources: tuple[SummarySource, ...], message_id: str) -> SummarySource | None:
    return next((source for source in sources if source.message_id == message_id), None)


def _find_public_source(
    sources: tuple[SummarySource, ...], message_id: str
) -> SummarySource | None:
    matches = [source for source in sources if source.public_message_id == message_id]
    return matches[0] if len(matches) == 1 else None


def resolve_source_status(
    row: ConversationPinnedSummary,
    active_sources: tuple[SummarySource, ...],
    historical_sources: tuple[SummarySource, ...],
) -> PinnedSummarySourceStatus:
    """Resolve whether the pinned immutable snapshot still matches its source."""

    active = _find_source(active_sources, row.source_message_id)
    if active is not None:
        return "current" if _text_hash(active.text.strip()) == row.source_text_hash else "changed"
    historical = _find_source(historical_sources, row.source_message_id)
    return "other_branch" if historical is not None else "deleted"


async def _shown(
    db: AsyncSession, conversation: Conversation, context: OrgContext
) -> frozenset[str] | None:
    """The messages that may be pinned or shown pinned. ``None`` if that is all of the chat."""
    try:
        await require_derived_read(db, conversation)
    except NotFoundError:
        return await shown_messages(db, conversation, context)
    return None


def _is_shown(message_id: str, conversation_id: uuid.UUID, shown: frozenset[str] | None) -> bool:
    return shown is None or str(parse_msg_id(message_id, conversation_id, 0)) in shown


async def lock_summary_source(
    db: AsyncSession, conversation_id: uuid.UUID, context: OrgContext
) -> tuple[Conversation, frozenset[str] | None]:
    conversation = await require_private_conversation(db, conversation_id, context)
    checked = conversation.memory_external_content_at
    shown = await _shown(db, conversation, context)
    locked = await lock_private_conversation(db, conversation_id, context)
    if locked.memory_external_content_at != checked:
        shown = await _shown(db, locked, context)
    return locked, shown


async def pin_summary(
    db: AsyncSession,
    target: PinSummaryTarget,
) -> ConversationPinnedSummary:
    """Persist a bounded snapshot of an assistant message on the active branch."""

    _, shown = await lock_summary_source(db, target.conversation_id, target.context)
    lookup = _find_public_source if target.id_kind == "public" else _find_source
    source = lookup(target.active_sources, target.message_id)
    if source is None or not _is_shown(source.message_id, target.conversation_id, shown):
        raise InvalidPinnedSummarySourceError("missing")
    if source.role != "assistant":
        raise InvalidPinnedSummarySourceError("not_assistant")
    normalized_text = source.text.strip()
    if not normalized_text:
        raise InvalidPinnedSummarySourceError("empty")

    row = await db.get(ConversationPinnedSummary, target.conversation_id)
    if row is None:
        row = ConversationPinnedSummary(conversation_id=target.conversation_id)
        db.add(row)
    row.source_message_id = source.message_id
    row.source_branch_checkpoint_id = source.branch_checkpoint_id
    row.snapshot_text = _bounded_snapshot(normalized_text)
    row.source_text_hash = _text_hash(normalized_text)
    await db.flush()
    return row


async def get_summary(
    db: AsyncSession,
    conversation_id: uuid.UUID,
    context: OrgContext,
) -> ConversationPinnedSummary | None:
    conversation = await require_private_conversation(db, conversation_id, context)
    row = await db.scalar(
        select(ConversationPinnedSummary)
        .join(Conversation, Conversation.id == ConversationPinnedSummary.conversation_id)
        .where(
            ConversationPinnedSummary.conversation_id == conversation_id,
            private_scope_predicate(Conversation, context),
        )
    )
    if row is None:
        return None
    shown = await _shown(db, conversation, context)
    return row if _is_shown(row.source_message_id, conversation_id, shown) else None


async def unpin_summary(db: AsyncSession, conversation_id: uuid.UUID, context: OrgContext) -> None:
    await lock_private_conversation(db, conversation_id, context)
    row = await db.get(ConversationPinnedSummary, conversation_id)
    if row is not None:
        await db.delete(row)


def serialize_summary(
    row: ConversationPinnedSummary,
    active_sources: tuple[SummarySource, ...],
    historical_sources: tuple[SummarySource, ...],
) -> PinnedConversationSummaryResponse:
    active = _find_source(active_sources, row.source_message_id)
    public_id = active.public_message_id if active else None
    if public_id and _find_public_source(active_sources, public_id) is None:
        public_id = None
    return PinnedConversationSummaryResponse(
        conversation_id=row.conversation_id,
        source_message_id=row.source_message_id,
        source_public_message_id=public_id,
        source_branch_checkpoint_id=row.source_branch_checkpoint_id,
        snapshot_text=row.snapshot_text,
        source_status=resolve_source_status(row, active_sources, historical_sources),
        created_at=row.created_at,
        updated_at=row.updated_at,
    )
