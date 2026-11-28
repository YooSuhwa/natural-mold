"""What a conversation is doing right now, from its runs and approval requests."""

from __future__ import annotations

import uuid
from typing import Literal

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.authz.conversation_run_scope import private_run_predicate
from app.authz.org_context import OrgContext
from app.models.approval_request import ApprovalRequest
from app.models.conversation_run import ConversationRun
from app.services import conversation_run_service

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
    active = await conversation_run_service.get_active_run(
        db, conversation_id=conversation_id, context=context
    )
    if active is not None:
        # A run that asked for an approval is waiting even before it has stopped.
        asked = await db.scalar(
            select(ApprovalRequest.id)
            .where(
                ApprovalRequest.run_id == active.id,
                ApprovalRequest.tenant_id == context.tenant_id,
                ApprovalRequest.status == "pending",
                ApprovalRequest.kind == "tool",
            )
            .limit(1)
        )
        return "interrupted" if asked is not None else "busy"
    waiting = await conversation_run_service.get_latest_interrupted_run(
        db, conversation_id=conversation_id, context=context
    )
    latest = await db.scalar(
        select(ConversationRun)
        .where(
            ConversationRun.conversation_id == conversation_id,
            private_run_predicate(context),
        )
        .order_by(ConversationRun.created_at.desc(), ConversationRun.id.desc())
        .limit(1)
    )
    if waiting is not None and latest is not None and waiting.id == latest.id:
        return "interrupted"
    return "error" if latest is not None and latest.status in _FAILED else "idle"
