"""Bind undelivered instructions to the specific approval batch they accompany."""

from __future__ import annotations

from datetime import UTC, datetime

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.approval_request import ApprovalRequest
from app.models.conversation_run import ConversationRun


async def pending_approval_batch(db: AsyncSession, run: ConversationRun) -> list[str]:
    rows = (
        await db.execute(
            select(
                ApprovalRequest.interrupt_id, ApprovalRequest.status, ApprovalRequest.expires_at
            ).where(
                ApprovalRequest.run_id == run.id,
                ApprovalRequest.conversation_id == run.conversation_id,
                ApprovalRequest.kind == "tool",
            )
        )
    ).all()
    if rows:
        now = datetime.now(UTC)
        return sorted(
            key
            for key, state, deadline in rows
            if state == "pending"
            and (deadline if deadline.tzinfo else deadline.replace(tzinfo=UTC)) > now
        )
    # A native interrupt may have no approval inbox record. The checkpoint interrupt
    # identifier on its interrupted run is the same one validated during resume.
    return [run.interrupt_id] if run.status == "interrupted" and run.interrupt_id else []


def resumed_approval_batch(run: ConversationRun) -> list[str]:
    batch = (run.metadata_json or {}).get("resumed_interrupt_ids")
    if isinstance(batch, list) and all(isinstance(key, str) for key in batch):
        return sorted(set(batch))
    return [run.interrupt_id] if run.interrupt_id else []
