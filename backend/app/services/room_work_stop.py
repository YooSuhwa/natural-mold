"""Stop one room assignment without starting a replacement or acknowledging its worker."""

from typing import Literal
from uuid import UUID

from sqlalchemy import Select, or_, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.exceptions import ConflictError
from app.models.conversation import Conversation
from app.models.conversation_run import (
    RUN_ACTIVE_STATUSES,
    RUN_TERMINAL_STATUSES,
    ConversationRun,
    ConversationRunToolReceipt,
    utc_now_naive,
)
from app.models.conversation_run_input import ConversationRunInput
from app.models.conversation_run_steer import ConversationRunSteer
from app.models.room_work import RoomAssignment
from app.models.room_work_execution import RoomAssignmentRun, RoomDelivery, RoomExecutionBinding

type StopResult = Literal["stopping", "stopped", "result_unknown"]
_TERMINAL = frozenset({"completed", "canceled", "failed", "rejected"})
_UNCONFIRMED = frozenset({"recovery_effect_unconfirmed", "prepared_run_lease_missing"})


def _run_ids(assignment: RoomAssignment) -> Select[tuple[UUID]]:
    return select(RoomAssignmentRun.run_id).where(
        RoomAssignmentRun.assignment_id == assignment.id,
        RoomAssignmentRun.binding_id == assignment.binding_id,
        RoomAssignmentRun.room_id == assignment.room_id,
    )


async def _latest_run_id(db: AsyncSession, assignment: RoomAssignment) -> UUID | None:
    # A resumed run is a new physical run of the same assignment.
    return await db.scalar(
        _run_ids(assignment).order_by(RoomAssignmentRun.request_run_number.desc()).limit(1)
    )


async def _settle_status(
    db: AsyncSession, assignment: RoomAssignment, run: ConversationRun | None
) -> StopResult:
    if assignment.wait_reason == "result_unknown":
        return "result_unknown"
    unknown = run is not None and (
        run.status == "stale"
        or run.error_code in _UNCONFIRMED
        or (run.cancel_requested_at is not None and run.cancellation_acknowledged_at is None)
    )
    if run is not None and not unknown:
        unknown = (
            await db.scalar(
                select(ConversationRunToolReceipt.run_id)
                .where(
                    ConversationRunToolReceipt.run_id.in_(_run_ids(assignment)),
                    ConversationRunToolReceipt.effect_kind != "read",
                    ConversationRunToolReceipt.status == "started",
                )
                .limit(1)
            )
            is not None
        )
    if unknown:
        assignment.hold_reason = None
        assignment.status = "waiting"
        assignment.wait_reason = "result_unknown"
        assignment.outcome = "stop_unconfirmed"
        return "result_unknown"

    if assignment.status in _TERMINAL:
        return "stopped"
    assignment.wait_reason = None
    assignment.hold_reason = None
    if (
        run is not None
        and run.status in {"completed", "failed"}
        and run.cancel_requested_at is None
    ):
        # The worker reached its own terminal state before it saw a cancellation request.
        assignment.status = run.status
        assignment.outcome = run.status
    else:
        assignment.status = "canceled"
        assignment.outcome = (
            "stopped_interrupted" if run is not None and run.status == "interrupted" else "stopped"
        )
    return "stopped"


async def finish_requested_stop(
    db: AsyncSession, assignment: RoomAssignment, run: ConversationRun
) -> bool:
    """Project a physical terminal transition while its run and current assignment are locked."""
    if (
        assignment.wait_reason != "stop"
        or not assignment.is_current
        or run.status not in RUN_TERMINAL_STATUSES
        or run.is_active
        or run.id != await _latest_run_id(db, assignment)
    ):
        return False
    await _settle_status(db, assignment, run)
    # Queue/steer cleanup acquires the conversation lock in a separate transaction.
    assignment.hold_reason = "stop_cleanup"
    return True


async def _close_assignment_inputs(
    db: AsyncSession, assignment: RoomAssignment, conversation_id: UUID | None
) -> None:
    from app.approvals.room_waits import cancel_assignment_approvals

    await db.execute(
        update(RoomDelivery)
        .where(RoomDelivery.assignment_id == assignment.id, RoomDelivery.status == "pending")
        .values(status="canceled")
    )
    if conversation_id is not None:
        admissions = select(RoomDelivery.input_id).where(
            RoomDelivery.assignment_id == assignment.id,
            RoomDelivery.conversation_id == conversation_id,
        )
        own_steers = (
            ConversationRunSteer.conversation_id == conversation_id,
            ConversationRunSteer.run_id.in_(_run_ids(assignment)),
        )
        rollovers = select(ConversationRunSteer.queued_input_id).where(*own_steers)
        await db.execute(
            update(ConversationRunInput)
            .where(
                ConversationRunInput.conversation_id == conversation_id,
                ConversationRunInput.status == "pending",
                or_(
                    ConversationRunInput.id.in_(admissions), ConversationRunInput.id.in_(rollovers)
                ),
            )
            .values(status="canceled", revision=ConversationRunInput.revision + 1)
        )
        # Retain receipts. No later resume should release an instruction for a stopped run.
        await db.execute(
            update(ConversationRunSteer)
            .where(*own_steers, ConversationRunSteer.status.in_(("pending", "held")))
            .values(status="needs_review")
        )
    await cancel_assignment_approvals(db, assignment.id, reason="room_stop")


def _await_stop(assignment: RoomAssignment) -> StopResult:
    if assignment.status not in _TERMINAL and assignment.wait_reason != "result_unknown":
        assignment.wait_reason = "stop"
    return "stopping"


async def stop_assignment(db: AsyncSession, assignment: RoomAssignment) -> StopResult:
    """Caller holds room, task and current assignment, and retries a pending stop after commit."""
    if not assignment.is_current:
        raise ConflictError("ROOM_ASSIGNMENT_CHANGED", "현재 배정 회차가 변경되었습니다.")

    conversation_id = None
    conversation = None
    if assignment.binding_id is not None:
        conversation_id = await db.scalar(
            select(RoomExecutionBinding.conversation_id).where(
                RoomExecutionBinding.id == assignment.binding_id,
                RoomExecutionBinding.task_id == assignment.task_id,
                RoomExecutionBinding.room_id == assignment.room_id,
            )
        )
        if conversation_id is None:
            raise ConflictError("ROOM_BINDING_MISSING", "배정에 연결된 대화를 찾을 수 없습니다.")
        # Some worker paths already hold the conversation/run before observing the assignment.
        # Keep the stop intent durable and retry rather than waiting in the reverse lock order.
        conversation = await db.scalar(
            select(Conversation)
            .where(Conversation.id == conversation_id, Conversation.source == "room")
            .with_for_update(skip_locked=True)
            .execution_options(populate_existing=True)
        )
        if conversation is None:
            return _await_stop(assignment)

    run_id = await _latest_run_id(db, assignment)
    run = None
    if run_id is not None:
        run = await db.scalar(
            select(ConversationRun)
            .where(ConversationRun.id == run_id)
            .with_for_update(skip_locked=True)
            .execution_options(populate_existing=True)
        )
        if run is None:
            return _await_stop(assignment)
        if run.status in RUN_ACTIVE_STATUSES:
            from app.services.conversation_run_state import request_cancel_run

            if conversation is None:
                raise ConflictError(
                    "ROOM_BINDING_MISSING", "배정에 연결된 대화를 찾을 수 없습니다."
                )
            _await_stop(assignment)
            conversation.queue_paused = True
            conversation.queue_paused_at = conversation.queue_paused_at or utc_now_naive()
            await request_cancel_run(db, run, reason="stop")
            return "stopping"

    # The physical run is now terminal, so its leftover inputs can be retired safely.
    await _close_assignment_inputs(db, assignment, conversation_id)
    if assignment.hold_reason == "stop_cleanup":
        assignment.hold_reason = None
    result = await _settle_status(db, assignment, run)
    await db.flush()
    return result
