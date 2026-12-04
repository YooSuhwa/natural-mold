"""Recheck rejected queued work after its failed slot claim has rolled back."""

from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.approvals.inbox import InboxError
from app.authz.conversation_agent_checks import current_authz
from app.authz.org_context import OrgContext
from app.authz.organization_execution_gateway import lock_room_command
from app.authz.room_execution_actor import load_room_work_actor, require_room_writable
from app.authz.service import AuthzService
from app.conversation_gate.decisions import GateReason, GateRejected
from app.conversation_gate.room_delivery import assignment_message_policy
from app.exceptions import ConflictError
from app.models.room_work import RoomAssignment, RoomMessage, RoomRequest, RoomTask
from app.security.ag_ui_delivery_envelope import InvalidDelivery
from app.services.room_work_lifecycle import fail_unlaunched_work
from app.services.room_work_queue import claim_room_assignment_slot


def _terminal_reason(error: Exception) -> str | None:
    if isinstance(error, GateRejected) and (
        error.reason == GateReason.STALE_POLICY or error.status == 422
    ):
        return error.reason.name.lower()
    if isinstance(error, ConflictError) and error.code in {"ROOM_RESUME_STALE", "ROOM_WORK_STALE"}:
        return error.code.lower()
    if isinstance(error, InvalidDelivery):
        return "room_resume_stale"
    if isinstance(error, InboxError) and error.code in {"approval_stale", "room_answer_stale"}:
        return "room_resume_stale"
    return None


async def settle_queued_dispatch_denial(
    db: AsyncSession,
    actor: OrgContext,
    assignment_id: UUID,
    error: Exception,
    *,
    authz: AuthzService | None = None,
) -> bool:
    """Retire only a still-invalid head. Temporary detector or checkpoint failures are retried."""
    if _terminal_reason(error) is None:
        return False
    scope = (
        select(RoomAssignment, RoomRequest)
        .join(RoomRequest, RoomRequest.id == RoomAssignment.request_id)
        .where(
            RoomAssignment.id == assignment_id,
            RoomAssignment.tenant_id == actor.tenant_id,
            RoomAssignment.org_id == actor.org_id,
            RoomRequest.requester_user_id == actor.user_id,
            RoomAssignment.is_current,
            RoomAssignment.status == "queued",
            RoomAssignment.wait_reason == "turn",
        )
    )
    room_id = await db.scalar(scope.with_only_columns(RoomAssignment.room_id))
    if room_id is None:
        return False
    await lock_room_command(db, actor, room_id)
    rows = (await db.execute(scope.execution_options(populate_existing=True))).one_or_none()
    if rows is None:
        return False
    assignment, request = rows
    service = authz or current_authz()
    state = await load_room_work_actor(db, actor, room_id, assignment.agent_id, service)
    require_room_writable(state)
    if (
        state.roster.id != assignment.room_agent_id
        or state.period.id != request.member_period_id
        or state.room.work_generation != assignment.room_work_generation
        or not await claim_room_assignment_slot(db, assignment.id, context=actor)
    ):
        return False

    try:
        if assignment.queue_priority > 0:
            from app.services.room_work_resume import waiting_room_answer

            # The same validated checkpoint and sealed intent as a real resume.
            # Reading it needs the slot, but does not create an input or a child run.
            await waiting_room_answer(db, assignment.id)
        else:
            task = await db.get_one(RoomTask, assignment.task_id)
            message = await db.get_one(RoomMessage, request.message_id)
            await assignment_message_policy(db, actor, assignment, task, message, service)
    except (GateRejected, ConflictError, InboxError, InvalidDelivery) as current:
        reason = _terminal_reason(current)
    else:
        reason = None
    finally:
        assignment.status, assignment.wait_reason = "queued", "turn"
    if reason is None:
        return False
    await fail_unlaunched_work(db, assignment, reason, rejected=True)
    return True
