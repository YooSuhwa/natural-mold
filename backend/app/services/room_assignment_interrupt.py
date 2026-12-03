"""Settle a physical room interrupt, retaining its checkpoint across a temporary outage."""

from psycopg import OperationalError as CheckpointUnavailable
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import load_only, noload

from app.approvals.recording import notify_requested
from app.approvals.room_recording import record_room_wait
from app.authz.room_execution_scope import room_context_for_run
from app.exceptions import AppError
from app.models.approval_request import ApprovalRequest
from app.models.conversation_run import ConversationRun
from app.models.room_work import RoomAssignment
from app.models.room_work_execution import RoomAssignmentRun
from app.services.room_work_budget import RoomBudgetExceeded


async def park_room_interrupt(
    db: AsyncSession, assignment: RoomAssignment, run: ConversationRun
) -> None:
    if not await db.scalar(
        select(
            select(RoomAssignmentRun.id)
            .where(
                RoomAssignmentRun.assignment_id == assignment.id,
                RoomAssignmentRun.binding_id == assignment.binding_id,
                RoomAssignmentRun.run_id == run.id,
            )
            .exists()
        )
    ):
        return
    try:
        async with db.begin_nested():
            context = await room_context_for_run(db, run.id, conversation_id=run.conversation_id)
            approvals: list[ApprovalRequest] = []
            reason = await record_room_wait(db, run, context, new_approvals=approvals)
            assignment.status = "waiting"
            assignment.wait_reason = reason or "result_unknown"
            assignment.outcome = None if reason else "interrupt_unavailable"
            if approvals:
                await db.flush()
                await notify_requested(db, approvals)
            return
    except AppError as exc:
        if exc.status < 500 and exc.code != "ROOM_READ_ONLY":
            assignment.status = "failed"
            assignment.wait_reason = None
            assignment.outcome = "authority_revoked"
            assignment.force_new_conversation = True
            return
    except (RoomBudgetExceeded, CheckpointUnavailable, OSError):
        pass
    # No cell or notification survived the savepoint. Keep the physical interrupt and
    # release the lane. The lifecycle sweep can inspect this same checkpoint again.
    assignment.status = "waiting"
    assignment.wait_reason = "observe_interrupt"
    assignment.outcome = None


async def retry_room_interrupt(db: AsyncSession, assignment: RoomAssignment) -> None:
    """Called with a locked current assignment by the company lifecycle sweep."""
    if (
        not assignment.is_current
        or assignment.status != "waiting"
        or assignment.wait_reason != "observe_interrupt"
    ):
        return
    link = RoomAssignmentRun
    latest = (
        select(link.run_id)
        .where(link.assignment_id == assignment.id, link.binding_id == assignment.binding_id)
        .order_by(link.request_run_number.desc())
        .limit(1)
        .scalar_subquery()
    )
    run = await db.scalar(
        select(ConversationRun)
        .options(
            load_only(
                ConversationRun.id,
                ConversationRun.conversation_id,
                ConversationRun.run_source,
                ConversationRun.agent_id,
                ConversationRun.tenant_id,
                ConversationRun.org_id,
                ConversationRun.user_id,
                ConversationRun.status,
                ConversationRun.cancel_requested_at,
                ConversationRun.interrupt_id,
                ConversationRun.credential_subject_user_id,
                raiseload=True,
            ),
            noload(ConversationRun.metrics),
        )
        .where(ConversationRun.id == latest, ConversationRun.status == "interrupted")
        .with_for_update(skip_locked=True)
    )
    if run is not None:
        await park_room_interrupt(db, assignment, run)
