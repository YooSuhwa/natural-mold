"""Disclosure boundary for chat history that lacks a complete-message projection."""

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from sqlalchemy.ext.asyncio import AsyncSession

from app.authz.conversation_scope import require_private_conversation
from app.authz.org_context import OrgContext
from app.models.conversation import Conversation
from app.services.ag_ui_read_target import conversation_output_policy, snapshot_required


@asynccontextmanager
async def allow_unprojected_history(
    db: AsyncSession, conversation: Conversation, context: OrgContext
) -> AsyncIterator[bool]:
    # Trace events may carry provider/tool objects and archive excerpts may already
    # be truncated. Neither can be checked as a complete web message.
    if conversation.source not in {"ui", "draft"}:
        yield True
        return
    policy = await conversation_output_policy(db, conversation, context)
    if policy is not None and policy.mode != "off":
        yield False
        return
    yield True
    # Reading a retained archive or remote trace may outlast a company policy change.
    current = await require_private_conversation(db, conversation.id, context)
    policy = await conversation_output_policy(db, current, context)
    if policy is not None and policy.mode != "off":
        raise snapshot_required()
