"""Stage 3-2 manager proposals against the tenant-scoped command service and real grants."""

# ruff: noqa: S101 -- failing assertions are the acceptance criteria

from __future__ import annotations

from collections.abc import Awaitable
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING
from uuid import UUID, uuid4

from room_http import give, revoke
from sqlalchemy import select

from app.exceptions import AppError
from app.models.conversation_run_input import ConversationRunInput
from app.models.room_work import RoomAssignment
from app.models.room_work_command import RoomWorkCommand
from app.models.room_work_execution import RoomAssignmentRun, RoomDelivery, RoomExecutionBinding
from app.services.room_work_commands import apply_room_work_command

if TYPE_CHECKING:
    from work_fixtures import Role, WorkFixture

    from app.services.room_work_commands import Operation, RoomCommandReceipt


async def command(
    fx: WorkFixture,
    role: Role,
    task_id: UUID,
    assignment_id: UUID,
    operation: Operation,
    *,
    target_agent_id: UUID | None = None,
    proposal_id: UUID | None = None,
    client_request_id: UUID | None = None,
) -> RoomCommandReceipt:
    async with fx.db(role) as db:
        return await apply_room_work_command(
            db,
            fx.actor(role),
            fx.room_id,
            task_id,
            expected_assignment_id=assignment_id,
            operation=operation,
            client_request_id=client_request_id or uuid4(),
            target_agent_id=target_agent_id,
            proposal_id=proposal_id,
        )


async def _denied(
    decision: Awaitable[object], *, statuses: tuple[int, ...], code: str | None = None
) -> str:
    try:
        await decision
    except AppError as error:
        status, reason = error.status, error.code
    else:
        raise AssertionError("An ineligible proposal decision succeeded")
    assert status in statuses, (status, reason)
    if code is not None:
        assert reason == code, reason
    return reason


async def _task_effects(fx: WorkFixture, task_id: UUID) -> dict[str, set[tuple]]:
    bindings = select(RoomExecutionBinding.conversation_id).where(
        RoomExecutionBinding.task_id == task_id
    )
    queries = {
        "attempts": select(
            RoomAssignment.id,
            RoomAssignment.agent_id,
            RoomAssignment.is_current,
            RoomAssignment.status,
            RoomAssignment.wait_reason,
        ).where(RoomAssignment.task_id == task_id),
        "bindings": bindings,
        "deliveries": select(RoomDelivery.id, RoomDelivery.input_id, RoomDelivery.status).where(
            RoomDelivery.task_id == task_id
        ),
        "physical_runs": select(RoomAssignmentRun.run_id).where(
            RoomAssignmentRun.task_id == task_id
        ),
        "inputs": select(ConversationRunInput.id).where(
            ConversationRunInput.conversation_id.in_(bindings)
        ),
    }
    async with fx.db("requester") as db:
        return {
            name: {tuple(row) for row in await db.execute(query)} for name, query in queries.items()
        }


async def verify_proposal_denials(
    fx: WorkFixture, task_id: UUID, assignment_id: UUID, replacement_id: UUID
) -> dict:
    """The API is up, chat workers stopped and the original attempt is stable."""
    before = await _task_effects(fx, task_id)
    assert {row[0] for row in before["attempts"] if row[2]} == {assignment_id}

    async def propose() -> UUID:
        receipt = await command(
            fx, "manager", task_id, assignment_id, "reassign", target_agent_id=replacement_id
        )
        assert receipt.status == "proposed"
        assert await _task_effects(fx, task_id) == before
        return receipt.id

    def decide(
        role: Role, proposal_id: UUID, *, reject: bool = False
    ) -> Awaitable[RoomCommandReceipt]:
        operation = "reject_proposal" if reject else "confirm_proposal"
        return command(fx, role, task_id, assignment_id, operation, proposal_id=proposal_id)

    first = await propose()
    rejected_by_role = {}
    for role in ("manager", "outsider"):
        rejected_by_role[role] = await _denied(
            decide(role, first), statuses=(404,), code="ROOM_NOT_FOUND"
        )
        assert await _task_effects(fx, task_id) == before
    rejected = await decide("requester", first, reject=True)
    assert rejected.status == "rejected"
    await _denied(decide("requester", first), statuses=(409,), code="ROOM_WORK_PROPOSAL_CLOSED")
    async with fx.db("requester") as db:
        row = await db.get(RoomWorkCommand, first)
        assert row is not None
        assert row.status == "rejected"
    assert await _task_effects(fx, task_id) == before

    overdue = await propose()
    async with fx.db("requester") as db:
        # Only the expiry instant is moved. The real command takes its normal clock path.
        row = await db.get(RoomWorkCommand, overdue)
        assert row is not None
        assert row.status == "proposed"
        row.expires_at = datetime.now(UTC) - timedelta(seconds=1)
    await _denied(decide("requester", overdue), statuses=(409,), code="ROOM_WORK_PROPOSAL_CLOSED")
    assert await _task_effects(fx, task_id) == before

    revoked = await propose()
    async with fx.client("manager") as manager:
        await revoke(manager, fx.agent_grants[replacement_id])
        try:
            revoked_reason = await _denied(decide("requester", revoked), statuses=(403, 404))
            assert await _task_effects(fx, task_id) == before
        finally:
            fx.agent_grants[replacement_id] = await give(
                manager, "agent", str(replacement_id), "user", str(fx.requester_id), "consumer"
            )
    # The separate replacement grant was restored without changing the requester's room
    # membership. Leave no live decision for the subsequent positive consent journey.
    closed = await decide("requester", revoked, reject=True)
    assert closed.status == "rejected"
    assert await _task_effects(fx, task_id) == before
    return {
        "non_requester_confirmations_denied": rejected_by_role,
        "rejected_and_expired_confirmations": "ROOM_WORK_PROPOSAL_CLOSED",
        "revoked_target_confirm_denied": revoked_reason,
        "added_assignments": 0,
        "added_inbox_rows": 0,
        "added_physical_runs": 0,
    }


async def verify_stale_proposal(
    fx: WorkFixture,
    task_id: UUID,
    old_assignment_id: UUID,
    proposal_id: UUID,
    new_assignment_id: UUID,
) -> dict:
    """Confirm the losing proposal after the winning replacement has finished."""
    before = await _task_effects(fx, task_id)
    assert old_assignment_id != new_assignment_id
    assert {row[0] for row in before["attempts"] if row[2]} == {new_assignment_id}
    assert old_assignment_id in {row[0] for row in before["attempts"] if not row[2]}
    reasons = {}
    for label, expected_attempt in (
        ("original_attempt", old_assignment_id),
        ("replacement_attempt", new_assignment_id),
    ):
        decision = command(
            fx, "requester", task_id, expected_attempt, "confirm_proposal", proposal_id=proposal_id
        )
        reason = await _denied(decision, statuses=(409,))
        assert reason in {"ROOM_WORK_STALE", "ROOM_WORK_PROPOSAL_CLOSED"}, reason
        reasons[label] = reason
        assert await _task_effects(fx, task_id) == before
    return {"losing_proposal_confirm_denied": reasons, "added_assignments_inputs_and_runs": 0}
