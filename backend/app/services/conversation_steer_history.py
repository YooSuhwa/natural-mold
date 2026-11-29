"""Restore pre-positioned root-chat supplements by their durable receipt identities."""

from collections.abc import Sequence
from typing import Any, cast

from langchain_core.messages import BaseMessage
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.agent_runtime.chat_steer_model_delivery import steer_message_id
from app.agent_runtime.message_utils import content_to_text
from app.agent_runtime.run_recovery_checkpoint import recoverable_input_id
from app.authz.conversation_input_scope import owned_input_predicate
from app.authz.org_context import OrgContext
from app.authz.scoping import private_scope_predicate
from app.conversation_runs.labels import looks_like_inbox_text
from app.conversation_runs.sources import AGENT_SOURCES
from app.models.conversation import Conversation
from app.models.conversation_run_input import ConversationRunInput
from app.models.conversation_run_steer import ConversationRunSteer
from app.schemas.conversation_graph_input import (
    INBOX_INPUT_MARKER,
    STEER_INPUT_MARKER,
    STEER_POSITION,
    agent_inbox_metadata,
)


async def restore_legacy_steers[T: BaseMessage | dict[str, Any]](
    db: AsyncSession,
    conversation: Conversation,
    context: OrgContext,
    messages: Sequence[T],
) -> list[T]:
    """The old marker was shared by private child instructions. Only label owner receipts."""
    previous_id = None
    previous_content: Any = ""
    candidates = {}
    inbox_candidates: dict[int, tuple[str, str]] = {}
    for index, message in enumerate(messages):
        if isinstance(message, BaseMessage):
            role, mid = message.type, message.id
            meta, content = message.response_metadata, message.content
        else:
            role, mid = message.get("type") or message.get("role"), message.get("id")
            meta, content = message.get("response_metadata"), message.get("content")
        if role in ("ai", "assistant"):
            previous_id = mid
            previous_content = content
        elif role in ("human", "user"):
            if (
                isinstance(mid, str)
                and isinstance(content, str)
                and not agent_inbox_metadata(meta)
                and looks_like_inbox_text(content)
            ):
                inbox_candidates[index] = (mid, content)
            if isinstance(meta, dict) and meta.get(STEER_INPUT_MARKER) is True:
                if STEER_POSITION not in meta and isinstance(mid, str):
                    candidates[index] = (
                        mid,
                        {
                            "message_id": previous_id,
                            "offset": len(content_to_text(previous_content)),
                        },
                    )
            else:
                previous_id, previous_content = None, ""
    restored = list(messages)
    if inbox_candidates:
        delivery_receipts = await _inbox_receipts(
            db, conversation, context, {text for _, text in inbox_candidates.values()}
        )
        for index, receipt in inbox_candidates.items():
            if receipt in delivery_receipts:
                restored[index] = _with_metadata(restored[index], {INBOX_INPUT_MARKER: True})
    if not candidates:
        return restored
    rows = await db.scalars(
        select(ConversationRunSteer.id).where(
            ConversationRunSteer.conversation_id == conversation.id,
            private_scope_predicate(ConversationRunSteer, context),
            ConversationRunSteer.delivery_started_at.is_not(None),
        )
    )
    known = {steer_message_id(row_id) for row_id in rows}
    for index, (mid, position) in candidates.items():
        if mid not in known:
            continue
        restored[index] = _with_metadata(restored[index], {STEER_POSITION: position})
    return restored


def _with_metadata[T: BaseMessage | dict[str, Any]](message: T, fields: dict[str, Any]) -> T:
    if isinstance(message, BaseMessage):
        merged = {**message.response_metadata, **fields}
        return cast(T, message.model_copy(update={"response_metadata": merged}))
    return cast(
        T, {**message, "response_metadata": {**(message.get("response_metadata") or {}), **fields}}
    )


async def _inbox_receipts(
    db: AsyncSession, conversation: Conversation, context: OrgContext, texts: set[str]
) -> set[tuple[str, str]]:
    """Old checkpoints lack a source marker. Match both durable identity and delivered text."""
    result: set[tuple[str, str]] = set()
    inputs = await db.execute(
        select(
            ConversationRunInput.id, ConversationRunInput.run_id, ConversationRunInput.input_payload
        ).where(
            ConversationRunInput.conversation_id == conversation.id,
            owned_input_predicate(context),
            ConversationRunInput.source.in_(AGENT_SOURCES),
            ConversationRunInput.run_id.is_not(None),
            ConversationRunInput.input_payload["messages"][0]["content"].as_string().in_(texts),
        )
    )
    for input_id, run_id, payload in inputs:
        messages = payload.get("messages")
        if (
            not isinstance(messages, list)
            or len(messages) != 1
            or not isinstance(messages[0], dict)
        ):
            continue
        message = messages[0]
        text = message.get("content")
        if isinstance(text, str):
            # Earlier rolled steers omitted their id and instead used the recovery anchor.
            result.add((str(message.get("id") or input_id), text))
            if not message.get("id") and run_id:
                result.add((recoverable_input_id(run_id), text))
    steers = await db.execute(
        select(ConversationRunSteer.id, ConversationRunSteer.text).where(
            ConversationRunSteer.conversation_id == conversation.id,
            private_scope_predicate(ConversationRunSteer, context),
            ConversationRunSteer.source.in_(AGENT_SOURCES),
            ConversationRunSteer.text.in_(texts),
            ConversationRunSteer.delivery_started_at.is_not(None),
        )
    )
    result.update((steer_message_id(row_id), text) for row_id, text in steers)
    return result
