"""A room assignment follows its exact physical run in the run transition transaction."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

import pytest
from langgraph.checkpoint.memory import InMemorySaver
from sqlalchemy import inspect, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import defer

from app.authz.conversation_agent_checks import bind_request_authz
from app.authz.fake import FakeAuthz
from app.authz.service import AuthzService
from app.database import bind_tenant, tenant_session
from app.models.approval_request import ApprovalRequest
from app.models.conversation import Conversation
from app.models.conversation_run import ConversationRun, ConversationRunToolReceipt
from app.models.conversation_run_input import ConversationRunInput
from app.models.room_work import RoomAssignment
from app.models.room_work_execution import RoomAssignmentRun
from app.models.room_work_wait import RoomQuestionWait
from app.services import conversation_run_queue_launch as launch
from app.services.conversation_run_creation import RunStatus
from app.services.conversation_run_state import request_cancel_run, transition_run
from app.services.room_assignment_interrupt import retry_room_interrupt
from app.services.room_assignment_run_state import observe_room_run
from tests.authz.queue_resource_fixture import queue_resource_sql
from tests.authz.test_private_queue_worker_read_order import private_selects
from tests.authz.unit_scope_fixture import unit_context
from tests.conftest import TEST_USER_ID, TestSession
from tests.rooms.room_execution_fixture import (
    APPROVAL_PAYLOAD,
    next_room_attempt,
    seed_unit_room_execution,
)
from tests.test_ag_ui_pending_checkpoint import PausedChat, ask, question


@pytest.fixture
async def worker(db: AsyncSession) -> AsyncSession:
    await bind_request_authz(AuthzService(FakeAuthz(), mode="legacy"))
    await bind_tenant(db, unit_context(TEST_USER_ID))
    return db


@pytest.mark.parametrize("terminal", ["completed", "failed"])
async def test_terminal_transition_settles_bound_assignment_atomically(
    worker: AsyncSession, terminal: RunStatus
) -> None:
    rows = await seed_unit_room_execution(worker)
    await worker.commit()
    run_id, assignment_id = rows.run.id, rows.assignment.id
    await transition_run(worker, rows.run, terminal, error_message="private error detail")
    await worker.refresh(rows.assignment)
    assert (rows.assignment.status, rows.assignment.wait_reason) == (terminal, None)
    assert rows.assignment.outcome != "private error detail"

    await worker.rollback()
    await worker.refresh(rows.run)
    await worker.refresh(rows.assignment)
    assert (rows.run.id, rows.run.status) == (run_id, "running")
    assert (rows.assignment.id, rows.assignment.status) == (assignment_id, "running")


async def test_unfinished_external_write_requires_confirmation(worker: AsyncSession) -> None:
    rows = await seed_unit_room_execution(worker)
    rows.run.owner_generation = 1
    worker.add(
        ConversationRunToolReceipt(
            run_id=rows.run.id,
            tenant_id=rows.actor.tenant_id,
            org_id=rows.actor.org_id,
            owner_generation=1,
            tool_call_id="synthetic-write",
            tool_name="synthetic_write",
            arguments_sha256="a" * 64,
            effect_kind="external_write",
            status="started",
        )
    )
    await worker.flush()
    await transition_run(worker, rows.run, "stale", error_code="worker_lost")
    await worker.refresh(rows.assignment)
    assert (rows.assignment.status, rows.assignment.wait_reason) == ("waiting", "result_unknown")


async def test_only_owning_worker_cancellation_acknowledgment_settles_assignment(
    worker: AsyncSession,
) -> None:
    rows = await seed_unit_room_execution(worker)
    rows.run.worker_instance_id = "owner"
    await request_cancel_run(worker, rows.run)
    await worker.refresh(rows.assignment)
    assert rows.assignment.status != "canceled"

    with pytest.raises(ValueError, match="owning worker"):
        await transition_run(worker, rows.run, "canceled", cancellation_ack_worker_id="other")
    await transition_run(worker, rows.run, "canceled", cancellation_ack_worker_id="owner")
    await worker.refresh(rows.assignment)
    assert rows.run.cancellation_acknowledged_at is not None
    assert (rows.assignment.status, rows.assignment.wait_reason) == ("canceled", None)


@pytest.mark.parametrize("conversation_source", ["ui", "room"])
async def test_unbound_physical_run_cannot_change_assignment(
    worker: AsyncSession, conversation_source: str
) -> None:
    rows = await seed_unit_room_execution(worker, waiting_approval=True)
    conversation = rows.conversation
    if conversation_source == "ui":
        conversation = Conversation(
            source="ui",
            user_id=rows.actor.user_id,
            org_id=rows.actor.org_id,
            tenant_id=rows.actor.tenant_id,
            agent_id=rows.agent.id,
            agent_name_snapshot=rows.agent.name,
            last_activity_at=datetime.now(UTC),
        )
        worker.add(conversation)
        await worker.flush()
    unbound = ConversationRun(
        user_id=rows.actor.user_id,
        org_id=rows.actor.org_id,
        tenant_id=rows.actor.tenant_id,
        agent_id=rows.agent.id,
        conversation_id=conversation.id,
        source="chat",
        run_source="CHAT",
        status="queued",
        is_active=True,
        input_preview="private input",
        metadata_json={"assignment_id": str(rows.assignment.id)},
    )
    worker.add(unbound)
    await worker.flush()
    run_id = unbound.id
    worker.expunge(unbound)
    projected = (
        await worker.scalars(
            select(ConversationRun)
            .where(ConversationRun.id == run_id)
            .options(
                defer(ConversationRun.source, raiseload=True),
                defer(ConversationRun.run_source, raiseload=True),
                defer(ConversationRun.input_preview, raiseload=True),
                defer(ConversationRun.metadata_json, raiseload=True),
            )
        )
    ).one()
    with queue_resource_sql(worker) as statements:
        await transition_run(worker, projected, "failed", error_code="launch_failed")
    assert private_selects(statements) == []
    await worker.refresh(rows.assignment)
    assert projected.status == "failed"
    assert {"source", "run_source", "input_preview", "metadata_json"} <= inspect(projected).unloaded
    assert (rows.assignment.status, rows.assignment.wait_reason) == ("waiting", "approval")


@pytest.mark.parametrize(
    ("payload", "kind"),
    [
        (APPROVAL_PAYLOAD, "approval"),
        (question("Synthetic question"), "question"),
        ({"type": "auth_required", "reason": "expired", "attempt": 1, "items": []}, "connection"),
    ],
)
async def test_checkpoint_interrupt_releases_slot_once_across_reacquisition(
    worker: AsyncSession, monkeypatch: pytest.MonkeyPatch, payload: dict[str, Any], kind: str
) -> None:
    rows = await seed_unit_room_execution(worker)
    memory = InMemorySaver()
    monkeypatch.setattr("app.agent_runtime.checkpointer.get_checkpointer", lambda: memory)
    chat = PausedChat(worker, rows.run, rows.conversation, rows.actor, memory)
    result = await chat.graph(wait=ask(payload)).ainvoke({"answers": []}, chat.config())
    [pending] = result["__interrupt__"]
    await worker.commit()

    await transition_run(worker, rows.run, "interrupted", interrupt_id=pending.id)
    await observe_room_run(worker, rows.run, previous_status="running")
    await worker.refresh(rows.assignment)
    assert (rows.assignment.status, rows.assignment.wait_reason) == ("waiting", kind)
    model = ApprovalRequest if kind == "approval" else RoomQuestionWait
    [wait_id] = (
        await worker.scalars(select(model.interrupt_id).where(model.run_id == rows.run.id))
    ).all()
    assert wait_id == pending.id

    # The dispatcher has granted this assignment the slot again. Its new
    # physical run will be inserted in a later transaction.
    rows.assignment.status = "running"
    rows.assignment.wait_reason = None
    await worker.commit()
    await observe_room_run(worker, rows.run, previous_status="running")
    await worker.refresh(rows.assignment)
    assert (rows.assignment.status, rows.assignment.wait_reason) == ("running", None)


async def test_replayed_parent_interrupt_cannot_pause_a_running_resume(
    worker: AsyncSession,
) -> None:
    rows = await seed_unit_room_execution(worker, waiting_approval=True)
    resumed = ConversationRun(
        user_id=rows.actor.user_id,
        org_id=rows.actor.org_id,
        tenant_id=rows.actor.tenant_id,
        agent_id=rows.agent.id,
        conversation_id=rows.conversation.id,
        parent_run_id=rows.run.id,
        source="resume",
        run_source=rows.run.run_source,
        status="queued",
        is_active=True,
    )
    worker.add(resumed)
    await worker.flush()
    decision = ConversationRunInput(
        conversation_id=rows.conversation.id,
        agent_id=rows.agent.id,
        user_id=rows.actor.user_id,
        client_request_id=str(resumed.id),
        source="resume",
        status="claimed",
        run_id=resumed.id,
        position=2,
        input_payload={},
    )
    worker.add(decision)
    await worker.flush()
    worker.add(
        RoomAssignmentRun(
            tenant_id=rows.actor.tenant_id,
            org_id=rows.actor.org_id,
            room_id=rows.room.id,
            request_id=rows.request.id,
            task_id=rows.task.id,
            assignment_id=rows.assignment.id,
            binding_id=rows.binding.id,
            conversation_id=rows.conversation.id,
            run_id=resumed.id,
            request_run_number=2,
            parent_run_id=rows.run.id,
            input_id=decision.id,
        )
    )
    rows.assignment.status = "running"
    rows.assignment.wait_reason = None
    await worker.flush()
    await transition_run(worker, resumed, "running", worker_instance_id="resume-worker")
    await observe_room_run(worker, rows.run, previous_status="running")
    await worker.refresh(rows.assignment)
    assert (rows.assignment.status, rows.assignment.wait_reason) == ("running", None)


async def test_late_terminal_event_does_not_settle_new_attempt(worker: AsyncSession) -> None:
    rows = await seed_unit_room_execution(worker)
    successor = await next_room_attempt(worker, rows)
    assert rows.conversation.id == successor.conversation.id
    await observe_room_run(worker, rows.run, previous_status="canceling")
    await worker.refresh(successor.assignment)
    assert (successor.assignment.is_current, successor.assignment.status) == (True, "running")


@pytest.mark.parametrize(
    ("error_code", "expected"),
    [("permission_revoked", "rejected"), ("queue_rehydrate_failed", "failed")],
)
async def test_prelaunch_cleanup_sets_assignment_without_loading_input(
    worker: AsyncSession, error_code: str, expected: str
) -> None:
    rows = await seed_unit_room_execution(worker)
    rows.run.status = "queued"
    rows.run.started_at = None
    await worker.commit()

    with queue_resource_sql(worker) as statements:
        await launch._fail_claimed_input(rows.input.id, error_code=error_code)
    assert private_selects(statements) == []
    await worker.refresh(rows.input)
    await worker.refresh(rows.run)
    await worker.refresh(rows.assignment)
    assert (rows.input.status, rows.run.status) == ("failed", "failed")
    assert (rows.assignment.status, rows.assignment.wait_reason) == (expected, None)


async def test_stale_before_worker_started_is_a_known_failure(worker: AsyncSession) -> None:
    rows = await seed_unit_room_execution(worker)
    rows.run.status = "queued"
    rows.run.started_at = None
    rows.run.worker_instance_id = None
    await worker.flush()
    await transition_run(worker, rows.run, "stale", error_code="stale_heartbeat")
    await worker.refresh(rows.assignment)
    assert (rows.assignment.status, rows.assignment.wait_reason) == ("failed", None)


async def test_unregistered_interrupt_requires_requester_confirmation(
    worker: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    rows = await seed_unit_room_execution(worker)
    memory = InMemorySaver()
    monkeypatch.setattr("app.agent_runtime.checkpointer.get_checkpointer", lambda: memory)
    await transition_run(worker, rows.run, "interrupted", interrupt_id="no-registered-wait")
    await worker.refresh(rows.assignment)
    assert (rows.assignment.status, rows.assignment.wait_reason) == ("waiting", "result_unknown")


async def test_budget_stop_overrides_normal_model_completion(worker: AsyncSession) -> None:
    rows = await seed_unit_room_execution(worker)
    physical = (
        await worker.scalars(
            select(RoomAssignmentRun).where(RoomAssignmentRun.run_id == rows.run.id)
        )
    ).one()
    physical.stop_code = "quota_exceeded"
    await worker.flush()
    await transition_run(worker, rows.run, "completed")
    await worker.refresh(rows.assignment)
    assert (rows.assignment.status, rows.assignment.wait_reason) == ("waiting", "budget")


@pytest.mark.parametrize(
    ("owner_generation", "status", "reason"),
    [(0, "waiting", "result_unknown"), (1, "failed", None)],
)
async def test_stale_without_writes_distinguishes_journaled_owner(
    worker: AsyncSession, owner_generation: int, status: str, reason: str | None
) -> None:
    rows = await seed_unit_room_execution(worker)
    rows.run.owner_generation = owner_generation
    rows.run.worker_instance_id = "lost-worker"
    await transition_run(worker, rows.run, "stale", error_code="stale_heartbeat")
    await worker.refresh(rows.assignment)
    assert (rows.assignment.status, rows.assignment.wait_reason) == (status, reason)


async def test_terminal_after_cancel_without_ack_requires_confirmation(
    worker: AsyncSession,
) -> None:
    rows = await seed_unit_room_execution(worker)
    rows.run.owner_generation = 1
    rows.run.worker_instance_id = "lost-worker"
    await request_cancel_run(worker, rows.run)
    await transition_run(worker, rows.run, "failed", error_code="worker_lost")
    await worker.refresh(rows.assignment)
    assert rows.run.cancellation_acknowledged_at is None
    assert (rows.assignment.status, rows.assignment.wait_reason) == ("waiting", "result_unknown")


async def test_revoked_requester_interrupt_fails_without_opening_checkpoint(
    worker: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    rows = await seed_unit_room_execution(worker)
    rows.period.ended_at = datetime.now(UTC)
    await worker.commit()

    def unexpected_checkpoint() -> None:
        pytest.fail("revoked requester reached the checkpoint store")

    monkeypatch.setattr("app.agent_runtime.checkpointer.get_checkpointer", unexpected_checkpoint)
    await transition_run(worker, rows.run, "interrupted", interrupt_id="revoked")
    await worker.refresh(rows.assignment)
    assert (rows.assignment.status, rows.assignment.outcome) == ("failed", "authority_revoked")
    assert await worker.scalar(select(RoomQuestionWait.id)) is None
    assert await worker.scalar(select(ApprovalRequest.id)) is None


@pytest.mark.parametrize("kind", ["question", "approval"])
async def test_checkpoint_outage_retains_physical_interrupt_and_retries_once(
    worker: AsyncSession, monkeypatch: pytest.MonkeyPatch, kind: str
) -> None:
    rows = await seed_unit_room_execution(worker)
    memory = InMemorySaver()
    chat = PausedChat(worker, rows.run, rows.conversation, rows.actor, memory)
    payload = APPROVAL_PAYLOAD if kind == "approval" else question("Synthetic retry")
    result = await chat.graph(wait=ask(payload)).ainvoke({"answers": []}, chat.config())
    [pending] = result["__interrupt__"]
    await worker.commit()

    def offline() -> None:
        raise OSError("synthetic checkpoint service outage")

    monkeypatch.setattr("app.agent_runtime.checkpointer.get_checkpointer", offline)
    await transition_run(worker, rows.run, "interrupted", interrupt_id=pending.id)
    await worker.commit()
    await worker.refresh(rows.assignment)
    assert (rows.assignment.status, rows.assignment.wait_reason) == ("waiting", "observe_interrupt")
    link = await worker.scalar(
        select(RoomAssignmentRun).where(RoomAssignmentRun.run_id == rows.run.id)
    )
    assert link is not None and link.observed_status == rows.run.status == "interrupted"
    assert await worker.scalar(select(RoomQuestionWait.id)) is None
    assert await worker.scalar(select(ApprovalRequest.id)) is None

    run_id, assignment_id = rows.run.id, rows.assignment.id
    policy = (rows.assignment.policy_version, rows.assignment.policy_hash)
    await worker.commit()
    monkeypatch.setattr("app.agent_runtime.checkpointer.get_checkpointer", lambda: memory)
    # After a restart the observer only has the assignment ID and its company.
    for _ in range(2):
        async with tenant_session(rows.actor, maker=TestSession) as sweep:
            current = await sweep.get_one(RoomAssignment, assignment_id, with_for_update=True)
            await retry_room_interrupt(sweep, current)
            await sweep.commit()

    async with tenant_session(rows.actor, maker=TestSession) as read:
        current = await read.get_one(RoomAssignment, assignment_id)
        assert (current.status, current.wait_reason) == ("waiting", kind)
        if kind == "approval":
            [approval] = (await read.scalars(select(ApprovalRequest))).all()
            assert (approval.interrupt_id, approval.run_id, approval.status) == (
                pending.id,
                run_id,
                "pending",
            )
            assert (approval.source, approval.room_assignment_id) == ("room", assignment_id)
            assert (approval.policy_version, approval.policy_hash) == policy
            assert await read.scalar(select(RoomQuestionWait.id)) is None
        else:
            [question_wait] = (await read.scalars(select(RoomQuestionWait))).all()
            assert (question_wait.interrupt_id, question_wait.run_id, question_wait.status) == (
                pending.id,
                run_id,
                "pending",
            )
            assert await read.scalar(select(ApprovalRequest.id)) is None
