"""Identify admitted room inputs without hydrating their private execution payload."""

from uuid import UUID

from sqlalchemy import and_, or_, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import aliased

from app.authz.room_execution_context import RoomExecutionContext
from app.authz.scoping import private_scope_predicate, same_private_scope
from app.conversation_gate.decisions import GateReason, GateRejected
from app.error_codes import conversation_not_found
from app.exceptions import AppError
from app.models.conversation_run import ConversationRun
from app.models.conversation_run_input import ConversationRunInput
from app.models.room_work import RoomAssignment
from app.models.room_work_execution import RoomDelivery


def room_start_deferred(error: AppError) -> bool:
    """An accepted Room input can start later with the same run and a fresh decision."""
    if isinstance(error, GateRejected):
        # A permanently stale admission requires a new command. Transient gate
        # unavailability can be retried against the same accepted policy and input.
        return error.status == 503 and error.reason != GateReason.STALE_POLICY
    return error.code in {"ROOM_READ_ONLY", "authz_unavailable"}


async def pending_room_input(db: AsyncSession, conversation_id: UUID) -> UUID | None:
    """Discover a candidate. The claim must authorize and lock this same input ID."""
    return await db.scalar(
        select(ConversationRunInput.id)
        .join(RoomDelivery, RoomDelivery.input_id == ConversationRunInput.id)
        .join(RoomAssignment, RoomAssignment.id == RoomDelivery.assignment_id)
        .where(
            ConversationRunInput.conversation_id == conversation_id,
            ConversationRunInput.status == "pending",
            RoomDelivery.conversation_id == conversation_id,
            RoomDelivery.status == "accepted",
            RoomAssignment.binding_id == RoomDelivery.binding_id,
            RoomAssignment.is_current.is_(True),
            RoomAssignment.status == "running",
            RoomAssignment.wait_reason.is_(None),
            RoomAssignment.hold_reason.is_(None),
        )
        .order_by(
            ConversationRunInput.priority.desc(),
            ConversationRunInput.position,
            ConversationRunInput.created_at,
            ConversationRunInput.id,
        )
        .limit(1)
    )


async def room_conversation_busy(db: AsyncSession, context: RoomExecutionContext) -> bool:
    """Another attempt may share this hidden thread. Read only its blocking state."""
    successor = aliased(ConversationRun)
    resumed = (
        select(successor.id)
        .where(
            successor.source == "resume",
            successor.parent_run_id == ConversationRun.id,
            successor.conversation_id == ConversationRun.conversation_id,
            same_private_scope(successor, ConversationRun),
            successor.agent_id == ConversationRun.agent_id,
        )
        .exists()
    )
    blocking = select(ConversationRun.id).where(
        ConversationRun.conversation_id == context.conversation_id,
        private_scope_predicate(ConversationRun, context),
        ConversationRun.agent_id == context.agent_id,
        or_(
            ConversationRun.is_active.is_(True),
            and_(ConversationRun.status == "interrupted", ~resumed),
        ),
    )
    return bool(await db.scalar(select(blocking.exists())))


async def bind_room_queue_run(
    db: AsyncSession,
    context: RoomExecutionContext,
    run: ConversationRun,
    *,
    input_id: UUID,
) -> None:
    """Charge and link exactly one physical run before its transaction hands off."""
    from app.services.room_work_budget import reserve_room_run_budget

    if not isinstance(context, RoomExecutionContext) or context.access != "execute":
        raise conversation_not_found()
    assignment = await db.get(RoomAssignment, context.assignment_id)
    if (
        assignment is None
        or not assignment.is_current
        or assignment.status != "running"
        or assignment.wait_reason is not None
        or assignment.hold_reason is not None
        or assignment.binding_id != context.binding_id
        or run.conversation_id != context.conversation_id
        or run.agent_id != assignment.agent_id
        or run.user_id != context.user_id
        or run.org_id != context.org_id
        or run.tenant_id != context.tenant_id
        or (run.source != "resume" and context.input_id != input_id)
    ):
        raise conversation_not_found()
    await reserve_room_run_budget(db, assignment, run, input_id=input_id)
