"""A replacement API/worker acts on the original Room assignment and its receipts."""

from datetime import timedelta
from unittest.mock import AsyncMock

import pytest
from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.agent_runtime.prepared_run_registry import LEASE_MISSING
from app.authz.conversation_agent_checks import bind_request_authz
from app.authz.room_execution_scope import room_context_for_input, room_context_for_run
from app.config import settings
from app.conversation_gate.decisions import GateReason, GateRejected
from app.exceptions import AppError
from app.models.conversation_run import ConversationRun, ConversationRunToolReceipt, utc_now_naive
from app.models.organization import Tenant
from app.models.room_work_execution import RoomAssignmentRun, RoomDelivery
from app.services import conversation_run_recovery as recovery
from app.services.conversation_run_cancellation_recovery import (
    finalize_workerless_cancel_before_start,
)
from app.services.conversation_run_creation_persistence import mark_stale_active_runs
from app.services.conversation_run_fence import claim_run_owner
from app.services.conversation_run_prepared_recovery import terminalize_orphaned_prepared_runs
from app.services.conversation_run_queue_claim import claim_next_input
from app.services.conversation_run_task_registry import RunTaskRegistry
from app.services.room_work import admit_room_request
from tests.conftest import TestSession
from tests.rooms.direct_work_fixture import make_direct_work
from tests.rooms.room_execution_fixture import ExecutionRows, seed_unit_room_execution


async def _recover_run(rows: ExecutionRows) -> int:
    return await recovery.recover_stale_chat_runs(
        session_factory=TestSession,
        company_session=lambda _scope: TestSession(),
        registry=RunTaskRegistry(worker_instance_id="replacement"),
        stale_before=utc_now_naive() - timedelta(minutes=1),
        run_id=rows.run.id,
    )


@pytest.mark.parametrize("receipt_status", ["started", "completed"])
async def test_room_takeover_releases_claim_without_repeating_an_external_write(
    db: AsyncSession, monkeypatch: pytest.MonkeyPatch, receipt_status: str
) -> None:
    rows = await seed_unit_room_execution(db)
    claim_run_owner(rows.run, "lost-worker")
    rows.run.heartbeat_at = utc_now_naive() - timedelta(hours=1)
    db.add(
        ConversationRunToolReceipt(
            run_id=rows.run.id,
            tool_call_id="send-1",
            tenant_id=rows.actor.tenant_id,
            org_id=rows.actor.org_id,
            owner_generation=1,
            arguments_sha256="0" * 64,
            tool_name="send",
            effect_kind="external_write",
            status=receipt_status,
        )
    )
    await db.commit()
    start = AsyncMock()
    monkeypatch.setattr(recovery, "start_conversation_run", start)

    assert await _recover_run(rows) == 0
    assert await _recover_run(rows) == 0

    await db.refresh(rows.run)
    await db.refresh(rows.input)
    await db.refresh(rows.conversation)
    assert (rows.run.status, rows.run.error_code) == ("failed", "recovery_effect_unconfirmed")
    assert rows.input.status == "failed" and rows.conversation.queue_paused
    assert rows.run.owner_generation == 1 and rows.run.recovery_attempts == 0
    start.assert_not_awaited()


async def test_room_takeover_retries_transient_authority_failure_without_changing_owner(
    db: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    rows = await seed_unit_room_execution(db)
    claim_run_owner(rows.run, "lost-worker")
    rows.run.heartbeat_at = utc_now_naive() - timedelta(hours=1)
    await db.commit()
    proof = AsyncMock(side_effect=AppError("authz_unavailable", "temporary", 503))
    monkeypatch.setattr("app.authz.room_execution_scope.room_context_for_run", proof)

    assert await _recover_run(rows) == 0

    assert proof.await_args is not None
    assert proof.await_args.args[1] == rows.run.id
    await db.refresh(rows.run)
    assert rows.run.status == "running" and rows.run.worker_instance_id == "lost-worker"
    assert rows.run.recovery_attempts == 0


async def test_room_takeover_honors_the_lost_workers_committed_quota_stop(db: AsyncSession) -> None:
    rows = await seed_unit_room_execution(db)
    claim_run_owner(rows.run, "lost-worker")
    rows.run.heartbeat_at = utc_now_naive() - timedelta(hours=1)
    await db.execute(
        update(RoomAssignmentRun)
        .where(RoomAssignmentRun.run_id == rows.run.id)
        .values(stop_code="quota_exceeded")
    )
    await db.commit()

    assert await _recover_run(rows) == 0

    await db.refresh(rows.run)
    assert (rows.run.status, rows.run.error_code) == ("failed", "quota_exceeded")
    assert rows.run.owner_generation == 1 and rows.run.recovery_attempts == 0


@pytest.mark.parametrize("external_write", [False, True])
async def test_over_budget_lost_worker_releases_its_slot_without_a_second_run(
    db: AsyncSession, monkeypatch: pytest.MonkeyPatch, external_write: bool
) -> None:
    rows = await seed_unit_room_execution(db)
    claim_run_owner(rows.run, "lost-worker")
    rows.run.heartbeat_at = utc_now_naive() - timedelta(hours=1)
    rows.request.deadline_at = utc_now_naive() - timedelta(minutes=1)
    if external_write:
        db.add(
            ConversationRunToolReceipt(
                run_id=rows.run.id,
                tool_call_id="send-before-expiry",
                tenant_id=rows.actor.tenant_id,
                org_id=rows.actor.org_id,
                owner_generation=1,
                arguments_sha256="0" * 64,
                tool_name="send",
                effect_kind="external_write",
                status="started",
            )
        )
    await db.commit()
    start = AsyncMock()
    monkeypatch.setattr(recovery, "start_conversation_run", start)

    assert await _recover_run(rows) == 0
    assert await _recover_run(rows) == 0

    await db.refresh(rows.run)
    await db.refresh(rows.input)
    await db.refresh(rows.assignment)
    await db.refresh(rows.conversation)
    expected_code = "recovery_effect_unconfirmed" if external_write else "room_budget_elapsed"
    assert (rows.run.status, rows.run.error_code) == ("failed", expected_code)
    assert rows.assignment.status == "waiting"
    assert rows.assignment.wait_reason == ("result_unknown" if external_write else "budget")
    assert rows.conversation.queue_paused is external_write
    assert rows.input.status == "failed" and rows.input.run_id == rows.run.id
    assert rows.run.owner_generation == 1 and rows.run.recovery_attempts == 0
    start.assert_not_awaited()


@pytest.mark.parametrize("detector_offline", [False, True])
async def test_room_takeover_checks_durable_input_before_rehydrating_configuration(
    db: AsyncSession, monkeypatch: pytest.MonkeyPatch, detector_offline: bool
) -> None:
    rows = await seed_unit_room_execution(db)
    claim_run_owner(rows.run, "lost-worker")
    rows.run.heartbeat_at = utc_now_naive() - timedelta(hours=1)
    rows.input.input_payload = {"messages": [{"role": "user", "content": "altered input"}]}
    await db.commit()
    monkeypatch.setattr(settings, "chat_run_recovery_enabled", True)
    resolve_config = AsyncMock()
    monkeypatch.setattr(recovery, "resolve_agent_context", resolve_config)
    if detector_offline:
        monkeypatch.setattr(
            recovery,
            "queue_admission_policy",
            AsyncMock(side_effect=GateRejected(GateReason.DETECTOR_UNAVAILABLE)),
        )

    assert await _recover_run(rows) == 0
    await db.refresh(rows.run)
    expected = ("running", None) if detector_offline else ("failed", "recovery_policy_changed")
    assert (rows.run.status, rows.run.error_code) == expected
    assert rows.run.recovery_attempts == 0
    resolve_config.assert_not_awaited()


async def test_lost_prepared_room_worker_cannot_ack_a_stop_on_behalf_of_its_predecessor(
    db: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    rows = await seed_unit_room_execution(db)
    rows.run.worker_instance_id = "lost-worker"
    rows.run.status = "canceling"
    rows.run.cancel_requested_at = utc_now_naive()
    rows.run.heartbeat_at = utc_now_naive() - timedelta(hours=1)
    rows.run.runtime_materialized_at = rows.run.heartbeat_at
    rows.run.runtime_materialization_sha256 = "f" * 64
    monkeypatch.setattr(settings, "prepared_run_lease_enabled", False)
    await db.commit()

    assert await terminalize_orphaned_prepared_runs(
        session_factory=TestSession, stale_before=utc_now_naive() - timedelta(minutes=1)
    ) == [rows.run.id]

    await db.refresh(rows.run)
    await db.refresh(rows.input)
    assert (rows.run.status, rows.run.error_code) == ("failed", LEASE_MISSING)
    assert rows.run.cancellation_acknowledged_at is None
    assert rows.input.status == "failed" and rows.input.run_id == rows.run.id


async def test_room_takeover_rechecks_a_genuine_queue_receipt_after_company_policy_changes(
    db: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    work = await make_direct_work(db)
    await bind_request_authz(work.authz)
    request = await admit_room_request(
        db, work.actor, message_id=work.message.id, agent_ids=[work.agents[0].id]
    )
    delivery = await db.scalar(select(RoomDelivery).where(RoomDelivery.request_id == request.id))
    assert delivery and delivery.input_id and delivery.conversation_id
    await db.commit()
    intake = await room_context_for_input(db, delivery.input_id)
    claimed = await claim_next_input(db, conversation_id=delivery.conversation_id, context=intake)
    assert claimed is not None
    run_id = claimed.run.id
    claimed.run.status = "running"
    claim_run_owner(claimed.run, "lost-worker")
    claimed.run.heartbeat_at = utc_now_naive() - timedelta(hours=1)
    await db.commit()

    context = await room_context_for_run(db, run_id)
    run = await db.get_one(ConversationRun, run_id, populate_existing=True)
    await recovery._require_room_recovery_admission(db, run, context)  # noqa: SLF001
    tenant = await db.get_one(Tenant, work.actor.tenant_id)
    tenant.updated_at = tenant.updated_at + timedelta(seconds=1)
    await db.commit()
    monkeypatch.setattr(settings, "chat_run_recovery_enabled", True)
    config = AsyncMock()
    monkeypatch.setattr(recovery, "resolve_agent_context", config)
    assert (
        await recovery.recover_stale_chat_runs(
            session_factory=TestSession,
            company_session=lambda _scope: TestSession(),
            registry=RunTaskRegistry(worker_instance_id="replacement"),
            stale_before=utc_now_naive() - timedelta(minutes=1),
            run_id=run_id,
        )
        == 0
    )
    await db.refresh(run)
    assert (run.status, run.error_code, run.recovery_attempts) == (
        "failed",
        "recovery_policy_changed",
        0,
    )
    config.assert_not_awaited()


async def test_long_downtime_keeps_unstarted_room_claim_and_cancellation_keeps_provenance(
    db: AsyncSession,
) -> None:
    rows = await seed_unit_room_execution(db)
    rows.run.status = "queued"
    rows.run.created_at = utc_now_naive() - timedelta(days=1)
    await db.commit()
    assert (
        await mark_stale_active_runs(
            db, stale_before=utc_now_naive(), worker_instance_id=None, include_workerless=True
        )
        == 0
    )
    rows.run.status = "canceling"
    rows.run.cancel_requested_at = utc_now_naive()
    await db.commit()

    assert await finalize_workerless_cancel_before_start(
        session_factory=TestSession, protected_run_ids=()
    ) == [rows.conversation.id]
    await db.refresh(rows.run)
    await db.refresh(rows.input)
    assert rows.run.status == "canceled" and rows.run.cancellation_acknowledged_at is not None
    assert rows.input.status == "claimed" and rows.input.run_id == rows.run.id
