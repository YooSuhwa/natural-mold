"""What a conversation is doing right now, from its runs and approval requests."""

from __future__ import annotations

import uuid
from typing import Literal

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.authz.conversation_run_scope import private_run_predicate
from app.authz.org_context import OrgContext
from app.authz.private_actor import require_private_actor
from app.models.conversation_run import ConversationRun
from app.services.conversation_steer_approval import pending_approval_ids

ConversationStatus = Literal["idle", "busy", "interrupted", "error"]
_FAILED = frozenset({"failed", "stale"})


async def conversation_status(
    db: AsyncSession, conversation_id: uuid.UUID, context: OrgContext
) -> ConversationStatus:
    """``busy`` while a run works, ``interrupted`` while one waits for the user's decision,
    ``error`` when the last run failed, otherwise ``idle``.

    Whatever puts input into a conversation uses this to choose between starting a run,
    giving the input to the running one, and holding it for after the decision.
    """
    await require_private_actor(db, context)
    run = (
        await db.execute(
            select(
                ConversationRun.id,
                ConversationRun.is_active,
                ConversationRun.status,
                ConversationRun.interrupt_id,
            )
            .where(
                ConversationRun.conversation_id == conversation_id,
                private_run_predicate(context),
            )
            .order_by(
                ConversationRun.is_active.desc(),
                ConversationRun.created_at.desc(),
                ConversationRun.id.desc(),
            )
            .limit(1)
        )
    ).one_or_none()
    if run is None:
        return "idle"
    if (run.is_active or run.status == "interrupted") and await pending_approval_ids(
        db, run.id, conversation_id, run.status, run.interrupt_id
    ):
        return "interrupted"
    if run.is_active:
        return "busy"
    return "error" if run.status in _FAILED else "idle"
