"""Restore pre-positioned root-chat supplements by their durable receipt identities."""

from collections.abc import Sequence
from typing import Any, cast

from langchain_core.messages import BaseMessage
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.agent_runtime.chat_steer_model_delivery import steer_message_id
from app.agent_runtime.message_utils import content_to_text
from app.authz.org_context import OrgContext
from app.authz.scoping import private_scope_predicate
from app.models.conversation import Conversation
from app.models.conversation_run_steer import ConversationRunSteer
from app.schemas.conversation_graph_input import STEER_INPUT_MARKER, STEER_POSITION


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
        msg = messages[index]
        if isinstance(msg, BaseMessage):
            metadata = {**msg.response_metadata, STEER_POSITION: position}
            restored[index] = cast(T, msg.model_copy(update={"response_metadata": metadata}))
        else:
            metadata = {**msg["response_metadata"], STEER_POSITION: position}
            restored[index] = cast(T, {**msg, "response_metadata": metadata})
    return restored
