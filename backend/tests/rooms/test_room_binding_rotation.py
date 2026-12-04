"""A same-agent retry may reuse only a clean, immediately preceding execution identity."""

from datetime import UTC, datetime
from uuid import uuid4

import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from app.agent_runtime.runtime_policy import LEGACY_RUNTIME_POLICY
from app.exceptions import ConflictError
from app.models.conversation_run import ConversationRun
from app.models.conversation_run_input import ConversationRunInput
from app.models.room_work import RoomAssignment
from app.models.room_work_execution import RoomAssignmentRun
from app.services.room_assignment_inbox import _bind_attempt  # noqa: PLC2701
from tests.rooms.room_execution_fixture import ExecutionRows, seed_unit_room_execution


async def _next_attempt(db: AsyncSession, rows: ExecutionRows) -> RoomAssignment:
    rows.assignment.status = "completed"
    rows.assignment.is_current = False
    await db.flush()
    current = RoomAssignment(
        room_id=rows.room.id,
        org_id=rows.actor.org_id,
        tenant_id=rows.actor.tenant_id,
        request_id=rows.request.id,
        task_id=rows.task.id,
        attempt_no=rows.assignment.attempt_no + 1,
        room_agent_id=rows.roster.id,
        agent_id=rows.agent.id,
        identity_mode=rows.assignment.identity_mode,
        credential_subject_user_id=rows.assignment.credential_subject_user_id,
        policy_hash=rows.assignment.policy_hash,
        policy_version=rows.assignment.policy_version,
        status="running",
    )
    db.add(current)
    await db.flush()
    return current


@pytest.mark.parametrize(
    ("case", "reuse"),
    [
        ("completed", True),
        ("acknowledged_stop", True),
        ("mode_changed", False),
        ("policy_changed", False),
        ("room_restored", False),
        ("interrupted", False),
        ("unacknowledged_stop", False),
    ],
)
async def test_retry_binding_requires_same_identity_and_clean_conversation(
    db: AsyncSession, case: str, reuse: bool
) -> None:
    rows = await seed_unit_room_execution(db)
    rows.run.is_active = False
    rows.run.status = "completed"
    current = await _next_attempt(db, rows)
    if case == "mode_changed":
        # Both modes resolve to the same user for their owner's own agent.
        rows.agent.identity_mode = "per_user"
        current.identity_mode = rows.agent.identity_mode
    elif case == "policy_changed":
        current.policy_hash = "b" * 64
    elif case == "room_restored":
        current.room_work_generation += 1
    elif case == "interrupted":
        rows.run.status = "interrupted"
    elif case in ("unacknowledged_stop", "acknowledged_stop"):
        rows.run.cancel_requested_at = datetime.now(UTC).replace(tzinfo=None)
        rows.run.status = "canceled" if case == "acknowledged_stop" else "stale"
        if case == "acknowledged_stop":
            rows.run.cancellation_acknowledged_at = rows.run.cancel_requested_at
    await db.flush()
    binding = await _bind_attempt(db, current, rows.actor, LEGACY_RUNTIME_POLICY)
    assert (binding.id == rows.binding.id) is reuse
    assert (binding.conversation_id == rows.conversation.id) is reuse
    assert binding.generation == (1 if reuse else 2)


async def test_predecessor_must_have_relinquished_physical_run(db: AsyncSession) -> None:
    rows = await seed_unit_room_execution(db)
    current = await _next_attempt(db, rows)
    current.force_new_conversation = True
    with pytest.raises(ConflictError, match="이전 배정"):
        await _bind_attempt(db, current, rows.actor, LEGACY_RUNTIME_POLICY)


@pytest.mark.parametrize("case", ["orphan", "mapped_only", "decided"])
async def test_only_a_mapped_resume_with_its_room_decision_closes_the_old_interrupt(
    db: AsyncSession, case: str
) -> None:
    rows = await seed_unit_room_execution(db, waiting_approval=True)
    child = ConversationRun(
        id=uuid4(),
        tenant_id=rows.actor.tenant_id,
        org_id=rows.actor.org_id,
        agent_id=rows.agent.id,
        user_id=rows.actor.user_id,
        conversation_id=rows.conversation.id,
        parent_run_id=rows.run.id,
        source="resume",
        run_source="CHAT",
        metadata_json={"resumed_interrupt_ids": [rows.run.interrupt_id]},
        status="completed",
        is_active=False,
    )
    db.add(child)
    await db.flush()
    if case != "orphan":
        queued = ConversationRunInput(
            agent_id=rows.agent.id,
            user_id=rows.actor.user_id,
            conversation_id=rows.conversation.id,
            run_id=child.id,
            source="resume",
            client_request_id=f"command:{child.id}",
            input_payload={},
            position=2,
            status="claimed",
        )
        db.add(queued)
        await db.flush()
        db.add(
            RoomAssignmentRun(
                org_id=rows.actor.org_id,
                tenant_id=rows.actor.tenant_id,
                room_id=rows.room.id,
                task_id=rows.task.id,
                request_id=rows.request.id,
                assignment_id=rows.assignment.id,
                binding_id=rows.binding.id,
                conversation_id=rows.conversation.id,
                input_id=queued.id,
                run_id=child.id,
                parent_run_id=rows.run.id,
                request_run_number=2,
            )
        )
        await db.flush()
    if case == "decided":
        assert rows.approval is not None
        rows.approval.decided_at = datetime.now(UTC)
        rows.approval.decided_by = rows.actor.user_id
        rows.approval.channel = "inbox"
        rows.approval.status = "approved"
        rows.approval.resumed_run_id = child.id
    current = await _next_attempt(db, rows)
    replacement = await _bind_attempt(db, current, rows.actor, LEGACY_RUNTIME_POLICY)
    assert (replacement.conversation_id == rows.conversation.id) == (case == "decided")
