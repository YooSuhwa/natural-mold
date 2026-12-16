"""Disclosure boundary for chat history that lacks a complete-message projection."""

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.authz.conversation_run_scope import private_run_predicate
from app.authz.conversation_scope import require_private_conversation
from app.authz.org_context import OrgContext
from app.guardrails.pinning import ADMISSION_METADATA_KEY
from app.models.conversation import Conversation
from app.models.conversation_run import ConversationRun
from app.models.message_event import MessageEvent
from app.schemas.conversation import TurnTraceResponse
from app.services.ag_ui_read_target import conversation_output_policy, snapshot_required


async def protected_trace_headers(
    db: AsyncSession, conversation: Conversation, context: OrgContext
) -> list[TurnTraceResponse]:
    """Correlate protected web turns without loading events, cursors or linked messages."""
    if conversation.agent_lifecycle_state == "purged" or conversation.source not in {"ui", "draft"}:
        return []
    pin = ConversationRun.metadata_json[ADMISSION_METADATA_KEY]
    runs = await db.scalars(
        select(ConversationRun.id).where(
            ConversationRun.conversation_id == conversation.id,
            private_run_predicate(context),
            pin["surface"].as_string() == "web_chat",
            pin["mode"].as_string().in_(("observe", "enforce")),
        )
    )
    visible = {str(run_id) for run_id in runs}
    if not visible:
        return []
    rows = await db.execute(
        select(MessageEvent.assistant_msg_id, MessageEvent.created_at, MessageEvent.completed_at)
        .where(MessageEvent.conversation_id == conversation.id)
        .order_by(MessageEvent.created_at)
    )
    return [
        TurnTraceResponse(
            assistant_msg_id=row.assistant_msg_id,
            events=[],
            last_event_id=None,
            created_at=row.created_at,
            completed_at=row.completed_at,
        )
        for row in rows
        if row.assistant_msg_id in visible
    ]


@asynccontextmanager
async def allow_unprojected_history(
    db: AsyncSession, conversation: Conversation, context: OrgContext
) -> AsyncIterator[bool]:
    if conversation.source not in {"ui", "draft"}:
        yield True
        return
    policy = await conversation_output_policy(db, conversation, context)
    if policy is not None and policy.mode != "off":
        yield False
        return
    yield True
    current = await require_private_conversation(db, conversation.id, context)
    policy = await conversation_output_policy(db, current, context)
    if policy is not None and policy.mode != "off":
        raise snapshot_required()
