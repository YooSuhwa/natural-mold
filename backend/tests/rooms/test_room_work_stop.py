"""Stopping an assignment preserves its physical slot and retires only its own input."""

from datetime import UTC, datetime, timedelta
from uuid import uuid4

import pytest
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.conversation_run import ConversationRun, ConversationRunToolReceipt, utc_now_naive
from app.models.conversation_run_input import ConversationRunInput
from app.models.conversation_run_steer import ConversationRunSteer
from app.models.room_work import RoomAssignment
from app.models.room_work_execution import RoomDelivery
from app.models.room_work_wait import RoomQuestionWait
from app.services.conversation_run_state import transition_run
from app.services.room_work_stop import finish_requested_stop, stop_assignment
from tests.rooms.room_execution_fixture import (
    ExecutionRows,
    next_room_attempt,
    seed_unit_room_execution,
)


async def test_stop_retains_the_slot_until_the_owning_worker_acknowledges(
    db: AsyncSession,
) -> None:
    rows = await seed_unit_room_execution(db)
    rows.run.worker_instance_id = "owner"
    await db.flush()
    assert await stop_assignment(db, rows.assignment) == "stopping"
    assert rows.run.status == "canceling"
    assert rows.run.cancel_requested_at is not None
    assert rows.run.cancellation_acknowledged_at is None
    assert (rows.assignment.status, rows.assignment.wait_reason) == ("running", "stop")
    await db.refresh(rows.conversation)
    assert rows.conversation.queue_paused

    # Repeating the command while the worker is still running must not release its slot.
    assert await stop_assignment(db, rows.assignment) == "stopping"
    await transition_run(db, rows.run, "canceled", cancellation_ack_worker_id="owner")
    await db.refresh(rows.run)
    await db.refresh(rows.assignment)
    assert rows.run.cancellation_acknowledged_at is not None
    assert (rows.assignment.status, rows.assignment.wait_reason) == ("canceled", None)
    assert await stop_assignment(db, rows.assignment) == "stopped"
    await db.refresh(rows.assignment)
    assert (rows.assignment.status, rows.assignment.wait_reason) == ("canceled", None)
    assert await db.scalar(select(func.count()).select_from(ConversationRun)) == 1


@pytest.mark.parametrize("terminal", ["failed", "stale", "canceled"])
async def test_stop_without_acknowledgement_requires_result_confirmation(
    db: AsyncSession, terminal: str
) -> None:
    rows = await seed_unit_room_execution(db)
    assert await stop_assignment(db, rows.assignment) == "stopping"
    rows.run.is_active = False
    rows.run.status = terminal
    rows.run.completed_at = utc_now_naive()
    await db.flush()
    assert await finish_requested_stop(db, rows.assignment, rows.run)
    assert await stop_assignment(db, rows.assignment) == "result_unknown"
    assert (rows.assignment.status, rows.assignment.wait_reason) == ("waiting", "result_unknown")
    assert rows.run.cancellation_acknowledged_at is None


@pytest.mark.parametrize(
    ("terminal", "error"),
    [
        ("stale", None),
        ("failed", "prepared_run_lease_missing"),
        ("failed", "recovery_effect_unconfirmed"),
    ],
)
async def test_stop_after_lost_worker_without_a_previous_cancel_is_indeterminate(
    db: AsyncSession, terminal: str, error: str | None
) -> None:
    rows = await seed_unit_room_execution(db)
    rows.run.is_active = False
    rows.run.status = terminal
    rows.run.error_code = error
    await db.flush()
    assert await stop_assignment(db, rows.assignment) == "result_unknown"
    assert (rows.assignment.status, rows.assignment.wait_reason) == ("waiting", "result_unknown")
    assert rows.run.cancel_requested_at is None


@pytest.mark.parametrize(
    ("effect", "receipt_status", "expected"),
    [
        ("external_write", "started", ("waiting", "result_unknown")),
        ("external_write", "completed", ("canceled", None)),
        ("read", "started", ("canceled", None)),
    ],
)
async def test_stop_checks_write_receipts_even_after_ack(
    db: AsyncSession, effect: str, receipt_status: str, expected: tuple[str, str | None]
) -> None:
    rows = await seed_unit_room_execution(db)
    receipt = ConversationRunToolReceipt(
        tenant_id=rows.actor.tenant_id,
        org_id=rows.actor.org_id,
        run_id=rows.run.id,
        tool_call_id="write-1",
        tool_name="synthetic_write",
        effect_kind=effect,
        status=receipt_status,
        owner_generation=1,
        arguments_sha256="c" * 64,
    )
    db.add(receipt)
    assert await stop_assignment(db, rows.assignment) == "stopping"
    rows.run.is_active = False
    rows.run.status = "canceled"
    rows.run.cancellation_acknowledged_at = utc_now_naive()
    await db.flush()
    assert await finish_requested_stop(db, rows.assignment, rows.run)
    assert (rows.assignment.status, rows.assignment.wait_reason) == expected
    await db.refresh(receipt)
    assert receipt.status == receipt_status


async def test_late_old_terminal_does_not_stop_current_attempt(db: AsyncSession) -> None:
    old = await seed_unit_room_execution(db)
    current = await next_room_attempt(db, old)
    assert await stop_assignment(db, current.assignment) == "stopping"
    assert not await finish_requested_stop(db, current.assignment, old.run)
    await db.refresh(current.assignment)
    assert (current.assignment.status, current.assignment.wait_reason) == ("running", "stop")


async def test_completed_result_survives_a_late_stop(db: AsyncSession) -> None:
    rows = await seed_unit_room_execution(db)
    rows.run.is_active = False
    rows.run.status = "completed"
    rows.assignment.status = "completed"
    rows.assignment.outcome = "completed"
    await db.flush()
    assert await stop_assignment(db, rows.assignment) == "stopped"
    await db.refresh(rows.assignment)
    assert (rows.assignment.status, rows.assignment.outcome) == ("completed", "completed")


async def test_cancel_queued_attempt_with_no_run_retires_only_its_outbox(
    db: AsyncSession,
) -> None:
    old = await seed_unit_room_execution(db)
    old.assignment.is_current = False
    old.assignment.status = "completed"
    old.run.is_active = False
    old.run.status = "completed"
    await db.flush()
    scope = {
        "room_id": old.room.id,
        "request_id": old.request.id,
        "task_id": old.task.id,
        "org_id": old.actor.org_id,
        "tenant_id": old.actor.tenant_id,
    }
    attempt = RoomAssignment(
        **scope,
        room_agent_id=old.roster.id,
        agent_id=old.agent.id,
        identity_mode=old.assignment.identity_mode,
        credential_subject_user_id=old.assignment.credential_subject_user_id,
        status="queued",
        wait_reason="turn",
        attempt_no=2,
    )
    db.add(attempt)
    await db.flush()
    queued = RoomDelivery(
        **scope,
        assignment_id=attempt.id,
        delivery_key=str(attempt.id),
        status="pending",
    )
    db.add(queued)
    await db.flush()

    assert await stop_assignment(db, attempt) == "stopped"
    await db.refresh(queued)
    assert (attempt.status, queued.status) == ("canceled", "canceled")
    await db.refresh(old.run)
    assert (old.run.status, old.run.cancel_requested_at) == ("completed", None)
    await db.refresh(old.delivery)
    assert old.delivery.status == "accepted"


async def _pending_input(db: AsyncSession, rows: ExecutionRows) -> ConversationRunInput:
    item = ConversationRunInput(
        conversation_id=rows.conversation.id,
        agent_id=rows.agent.id,
        user_id=rows.actor.user_id,
        client_request_id=str(uuid4()),
        source="steer",
        status="pending",
        position=4,
        input_payload={"content": "synthetic"},
    )
    db.add(item)
    await db.flush()
    return item


def _steer(
    rows: ExecutionRows,
    index: int,
    status: str,
    queued_input: ConversationRunInput | None = None,
) -> ConversationRunSteer:
    return ConversationRunSteer(
        tenant_id=rows.actor.tenant_id,
        org_id=rows.actor.org_id,
        conversation_id=rows.conversation.id,
        run_id=rows.run.id,
        user_id=rows.actor.user_id,
        client_request_id=uuid4(),
        sequence=index,
        text="synthetic instruction",
        status=status,
        queued_input_id=queued_input.id if queued_input else None,
    )


async def test_interrupted_stop_closes_waits_and_retires_exact_attempt_inputs(
    db: AsyncSession,
) -> None:
    old = await seed_unit_room_execution(db)
    rows = await next_room_attempt(db, old, waiting_approval=True)
    assert rows.approval is not None
    wait = RoomQuestionWait(
        tenant_id=rows.actor.tenant_id,
        org_id=rows.actor.org_id,
        room_id=rows.room.id,
        request_id=rows.request.id,
        task_id=rows.task.id,
        assignment_id=rows.assignment.id,
        conversation_id=rows.conversation.id,
        run_id=rows.run.id,
        interrupt_id="question-2",
        target_user_id=rows.actor.user_id,
        kind="question",
        expires_at=datetime.now(UTC) + timedelta(hours=1),
    )
    pending = await _pending_input(db, rows)
    delivery = RoomDelivery(
        tenant_id=rows.actor.tenant_id,
        org_id=rows.actor.org_id,
        room_id=rows.room.id,
        request_id=rows.request.id,
        task_id=rows.task.id,
        assignment_id=rows.assignment.id,
        binding_id=rows.binding.id,
        conversation_id=rows.conversation.id,
        input_id=pending.id,
        delivery_key=str(uuid4()),
        status="accepted",
    )
    rolled = await _pending_input(db, rows)
    previous_rolled = await _pending_input(db, old)
    held = _steer(rows, 2, "held")
    pending_steer = _steer(rows, 3, "pending")
    db.add_all(
        [
            wait,
            delivery,
            _steer(old, 1, "queued", previous_rolled),
            held,
            pending_steer,
            _steer(rows, 4, "queued", rolled),
        ]
    )
    await db.flush()

    assert await stop_assignment(db, rows.assignment) == "stopped"
    for changed in (pending, rolled, previous_rolled, held, pending_steer, rows.approval, wait):
        await db.refresh(changed)
    assert (rows.assignment.status, rows.assignment.outcome) == ("canceled", "stopped_interrupted")
    assert (rows.approval.status, wait.status) == ("canceled", "canceled")
    assert (pending.status, rolled.status, previous_rolled.status) == (
        "canceled",
        "canceled",
        "pending",
    )
    assert (held.status, pending_steer.status) == ("needs_review", "needs_review")
    assert await db.scalar(select(func.count()).select_from(ConversationRun)) == 2
