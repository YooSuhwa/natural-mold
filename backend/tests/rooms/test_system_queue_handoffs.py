"""Detached launches and cleanup must use the physical turn identified by their caller."""

from __future__ import annotations

from datetime import UTC, datetime
from unittest.mock import AsyncMock
from uuid import UUID, uuid4

import pytest
from sqlalchemy import delete, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.authz.room_execution_context import RoomExecutionContext
from app.conversation_gate.policy import GatePolicy
from app.conversation_runs import jobs
from app.conversation_runs.site import ROOM_RUN_JOB, RUN_JOB
from app.guardrails.pinning import ADMISSION_METADATA_KEY
from app.jobs.context import JobContext
from app.models.conversation import Conversation
from app.models.conversation_run import ConversationRun
from app.models.conversation_run_input import ConversationRunInput
from app.models.job import Job
from app.models.room_work_execution import RoomAssignmentRun, RoomDelivery
from app.services import conversation_run_queue_claim as queue_claim
from app.services import conversation_run_queue_launch as launch
from app.services import conversation_run_queue_worker
from app.services.conversation_run_queue_worker import dispatch_next_for_conversation
from tests.authz.queue_resource_fixture import queue_resource_sql
from tests.authz.test_private_queue_worker_read_order import private_selects
from tests.conftest import TestSession
from tests.integration._seed import seed_conversation_with_agent
from tests.rooms.room_execution_fixture import next_room_attempt, seed_unit_room_execution


async def _claimed_resume(
    db: AsyncSession, source: str
) -> tuple[ConversationRunInput, ConversationRun, UUID]:
    # The previous and current turns legitimately have the same owner, tenant,
    # conversation and agent. Only the physical run distinguishes this retry.
    conversation = await db.get(Conversation, await seed_conversation_with_agent())
    assert conversation is not None
    conversation.source = source
    parent = ConversationRun(
        conversation_id=conversation.id,
        agent_id=conversation.agent_id,
        user_id=conversation.user_id,
        tenant_id=conversation.tenant_id,
        org_id=conversation.org_id,
        source="chat",
        status="interrupted",
        is_active=False,
    )
    db.add(parent)
    await db.flush()
    resumed = ConversationRun(
        conversation_id=conversation.id,
        agent_id=conversation.agent_id,
        user_id=conversation.user_id,
        tenant_id=conversation.tenant_id,
        org_id=conversation.org_id,
        parent_run_id=parent.id,
        source="resume",
        status="queued",
        is_active=True,
    )
    db.add(resumed)
    await db.flush()
    queued = ConversationRunInput(
        conversation_id=conversation.id,
        agent_id=conversation.agent_id,
        user_id=conversation.user_id,
        run_id=resumed.id,
        client_request_id="checked-resume",
        position=1,
        revision=1,
        source="resume",
        status="claimed",
        input_payload={"messages": []},
        attachment_ids=[],
    )
    db.add(queued)
    await db.commit()
    return queued, resumed, parent.id


@pytest.mark.parametrize("source", ["ui", "room"])
async def test_failed_resume_only_reconciles_private_waiters_for_a_private_parent(
    db: AsyncSession, monkeypatch: pytest.MonkeyPatch, source: str
) -> None:
    queued, resumed, _ = await _claimed_resume(db, source)
    settle = AsyncMock()
    monkeypatch.setattr("app.approvals.waiters.settle_best_effort", settle)

    with queue_resource_sql(db) as statements:
        await launch._fail_claimed_input(queued.id, error_code="queue_rehydrate_failed")

    assert private_selects(statements) == []
    await db.refresh(queued)
    await db.refresh(resumed)
    assert queued.status == "failed"
    assert resumed.status == "failed" and not resumed.is_active
    if source == "room":
        settle.assert_not_awaited()
    else:
        settle.assert_awaited_once()
        assert settle.await_args and settle.await_args.args[:2] == (resumed.id, "failed")


@pytest.mark.parametrize("change", ["none", "replacement_input", "private_job"])
async def test_reclaimed_room_job_keeps_the_input_of_its_own_physical_turn(
    db: AsyncSession, monkeypatch: pytest.MonkeyPatch, change: str
) -> None:
    old = await seed_unit_room_execution(db)
    current = await next_room_attempt(db, old)
    old.run.source = "resume"
    old.input.source = "resume"
    policy = GatePolicy(tenant_id=old.actor.tenant_id, mode="off")
    old.input.admission_policy_snapshot = policy.to_snapshot()
    old.input.admission_policy_version = policy.version
    old.input.admission_inspection_status = "not_required"
    old.input.admission_detector_version = None
    old.run.metadata_json = {
        "queue_input_id": str(old.input.id),
        ADMISSION_METADATA_KEY: policy.to_snapshot(),
    }
    job = Job(
        type=RUN_JOB if change == "private_job" else ROOM_RUN_JOB,
        resource_id=str(old.run.id),
        idempotency_key=str(old.run.id),
        tenant_id=old.actor.tenant_id,
        org_id=old.actor.org_id,
        actor_id=old.actor.user_id,
        state="running",
        attempts=2,
        run_after=datetime.now(UTC),
        payload={
            "run_id": str(old.run.id),
            "input_id": str(current.input.id if change == "replacement_input" else old.input.id),
        },
    )
    db.add(job)
    await db.commit()
    resume = AsyncMock()
    start = AsyncMock()
    monkeypatch.setattr("app.approvals.waiters.settle_reclaimed", resume)
    monkeypatch.setattr(jobs, "_start", start)
    claim = JobContext(
        job_id=job.id,
        tenant_id=job.tenant_id,
        org_id=job.org_id,
        actor_id=job.actor_id,
        type=job.type,
        attempt=job.attempts,
        payload=job.payload,
        session=TestSession,
        _progress=AsyncMock(),
    )

    result = await jobs.run_job(claim)

    assert result == {"status": "canceled" if change == "none" else "missing"}
    start.assert_not_awaited()
    resume.assert_not_awaited()
    await db.refresh(current.run)
    await db.refresh(current.input)
    assert current.run.status == "running"
    assert current.input.status == "claimed"


async def test_dispatch_keeps_the_verified_input_when_another_accepted_delivery_becomes_first(
    db: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:

    rows = await seed_unit_room_execution(db)
    # Recreate the durable state immediately after inbox commit, before first claim.
    await db.execute(delete(RoomAssignmentRun).where(RoomAssignmentRun.run_id == rows.run.id))
    accepted = rows.input
    accepted.run_id = None
    accepted.status = "pending"
    await db.flush()
    await db.delete(rows.run)
    accepted.priority = 1
    sibling_id = uuid4()
    sibling = ConversationRunInput(
        id=sibling_id,
        sender_task_id=rows.binding.task_id,
        delivery_key=str(sibling_id),
        conversation_id=rows.conversation.id,
        agent_id=rows.agent.id,
        user_id=rows.actor.user_id,
        source="chat",
        client_request_id=f"room:{sibling_id}",
        status="pending",
        position=2,
        priority=0,
        input_payload={"messages": [{"role": "user", "content": "second checked input"}]},
        attachment_ids=[],
    )
    db.add(sibling)
    await db.flush()
    db.add(
        RoomDelivery(
            id=sibling_id,
            tenant_id=rows.actor.tenant_id,
            org_id=rows.actor.org_id,
            room_id=rows.room.id,
            request_id=rows.request.id,
            task_id=rows.task.id,
            assignment_id=rows.assignment.id,
            binding_id=rows.binding.id,
            conversation_id=rows.conversation.id,
            input_id=sibling.id,
            delivery_key=str(sibling.id),
            status="accepted",
        )
    )
    await db.commit()
    resolve = conversation_run_queue_worker.room_context_for_input

    async def change_priority_after_resolution(
        session: AsyncSession, input_id: UUID, *, conversation_id: UUID
    ) -> RoomExecutionContext:
        verified = await resolve(session, input_id, conversation_id=conversation_id)
        assert verified.input_id == accepted.id
        # Both inputs can run. Reordering them cannot transfer an existing proof.
        await session.execute(
            update(ConversationRunInput)
            .where(ConversationRunInput.id == sibling.id)
            .values(priority=100)
        )
        return verified

    monkeypatch.setattr(
        conversation_run_queue_worker, "room_context_for_input", change_priority_after_resolution
    )

    class ReachedAdmission(Exception):
        pass

    async def observe_admission(
        session: AsyncSession,
        queued: ConversationRunInput,
        context: RoomExecutionContext,
        *,
        conversation_source: str,
    ) -> None:
        assert isinstance(context, RoomExecutionContext)
        assert context.input_id == queued.id == accepted.id
        assert context.assignment_id == rows.assignment.id
        assert context.binding_id == rows.binding.id
        assert conversation_source == "room"
        raise ReachedAdmission

    monkeypatch.setattr(queue_claim, "queue_admission_policy", observe_admission)
    with pytest.raises(ReachedAdmission):
        await dispatch_next_for_conversation(rows.conversation.id)

    statuses = await db.scalars(
        select(ConversationRunInput.status).where(
            ConversationRunInput.id.in_([sibling.id, accepted.id])
        )
    )
    assert list(statuses) == ["pending", "pending"]


async def test_revoked_room_launch_never_loads_the_payload_or_agent_instructions(
    db: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    rows = await seed_unit_room_execution(db)
    rows.input.input_payload = {"messages": [{"role": "user", "content": "private test input"}]}
    rows.period.ended_at = datetime.now(UTC)
    rows.run.status = "queued"
    await db.commit()
    prepare = AsyncMock()
    start = AsyncMock()
    monkeypatch.setattr(conversation_run_queue_worker, "resolve_agent_context", prepare)
    monkeypatch.setattr(conversation_run_queue_worker, "start_conversation_run", start)

    with queue_resource_sql(db) as statements:
        await launch.launch_claimed_input_here(rows.input.id, expected_run_id=rows.run.id)

    prepare.assert_not_awaited()
    start.assert_not_awaited()
    assert not private_selects(statements)
    assert not any(
        "agents.system_prompt" in sql.lower()
        for sql in statements
        if sql.lower().startswith("select")
    )


async def test_late_failure_of_previous_run_cannot_terminalize_its_successor(
    db: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    queued, current, old_run_id = await _claimed_resume(db, "room")
    settle = AsyncMock()
    monkeypatch.setattr("app.approvals.waiters.settle_best_effort", settle)
    with queue_resource_sql(db) as statements:
        await launch._fail_claimed_input(
            queued.id, error_code="queue_rehydrate_failed", expected_run_id=old_run_id
        )

    settle.assert_not_awaited()
    assert not private_selects(statements)
    await db.refresh(current)
    await db.refresh(queued)
    assert current.status == "queued" and current.is_active
    assert queued.status == "claimed" and queued.revision == 1
