"""Recheck persisted Room work against current feature, roster and membership state."""

from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.approvals import room_waits, service
from app.authz.conversation_agent_checks import bind_request_authz
from app.authz.fake import FakeAuthz
from app.authz.room_execution_context import RoomExecutionContext
from app.authz.service import AuthzService
from app.config import settings
from app.database import bind_tenant
from app.exceptions import AppError
from app.feature_settings import PROJECTS_ROOMS, with_feature
from app.models.conversation_run import ConversationRun, ConversationRunToolReceipt
from app.models.organization import OrganizationMember, Tenant
from app.models.room import RoomMemberPeriod
from app.models.room_work import RoomAssignment
from app.models.room_work_execution import RoomAssignmentRun
from app.services import rooms
from app.services.conversation_run_state import transition_run
from app.services.room_agent_bindings import retire_room_agent
from app.services.room_membership import reconcile_room_members
from app.services.room_work import _new_attempt, dispatch_room_assignment
from app.services.room_work_lifecycle import reconcile_room_assignment_lifecycle
from tests.authz.d04_support import Unavailable, allow
from tests.authz.unit_scope_fixture import unit_context
from tests.conftest import TEST_USER_ID
from tests.rooms.room_execution_fixture import (
    APPROVAL_PAYLOAD,
    ExecutionRows,
    seed_unit_room_execution,
)


@dataclass
class Case:
    db: AsyncSession
    rows: ExecutionRows
    authz: AuthzService

    async def reconcile(self, assignment: RoomAssignment) -> None:
        await reconcile_room_assignment_lifecycle(self.db, assignment.id, authz=self.authz)
        await self.db.commit()
        await self.db.refresh(assignment)

    async def feature(self, enabled: bool) -> None:
        company = await self.db.get(Tenant, self.rows.actor.tenant_id)
        assert company is not None
        company.settings = with_feature(company.settings, PROJECTS_ROOMS, enabled)
        await self.db.commit()


@pytest.fixture
async def case(db: AsyncSession) -> Case:
    await bind_tenant(db, unit_context(TEST_USER_ID))
    rows = await seed_unit_room_execution(db, waiting_approval=True)
    await db.commit()
    return Case(db, rows, AuthzService(FakeAuthz(), mode="legacy"))


async def _queued(case: Case) -> RoomAssignment:
    """Queue a new attempt on the original task, retaining its ended run as history."""
    db, rows = case.db, case.rows
    rows.assignment.is_current = False
    rows.assignment.status = "failed"
    rows.assignment.wait_reason = None
    assert rows.approval is not None
    rows.approval.status = "expired"
    await db.flush()
    assignment = await _new_attempt(
        db,
        rows.actor,
        rows.request,
        rows.task,
        rows.roster,
        rows.agent,
        authz=case.authz,
        attempt_no=2,
        input_version=rows.assignment.input_version,
    )
    await db.commit()
    return assignment


async def _only_original_run(case: Case) -> None:
    original = case.rows.run.id
    runs = await case.db.scalars(select(ConversationRun.id))
    assert list(runs) == [original]
    links = await case.db.scalars(select(RoomAssignmentRun.run_id))
    assert list(links) == [original]


async def test_admission_closure_holds_queued_attempt_until_reopened(case: Case) -> None:
    assignment = await _queued(case)
    await case.feature(False)
    await case.reconcile(assignment)
    assert (assignment.status, assignment.wait_reason, assignment.hold_reason) == (
        "waiting",
        "held",
        "turn",
    )
    assert assignment.binding_id is None
    await case.reconcile(assignment)
    assert assignment.hold_reason == "turn"
    await case.feature(True)
    await case.reconcile(assignment)
    assert (assignment.status, assignment.wait_reason, assignment.hold_reason) == (
        "queued",
        "turn",
        None,
    )
    assert assignment.queue_priority == 0
    await _only_original_run(case)


async def test_reenable_restores_unanswered_approval_without_launching(case: Case) -> None:
    rows = case.rows
    assert rows.approval is not None
    await case.feature(False)
    await case.reconcile(rows.assignment)
    assert (rows.assignment.status, rows.assignment.wait_reason, rows.assignment.hold_reason) == (
        "waiting",
        "held",
        "approval",
    )
    await case.feature(True)
    await case.reconcile(rows.assignment)
    assert (rows.assignment.status, rows.assignment.wait_reason, rows.assignment.hold_reason) == (
        "waiting",
        "approval",
        None,
    )
    await case.db.refresh(rows.approval)
    assert rows.approval.status == "pending"
    assert rows.approval.resumed_run_id is None
    await _only_original_run(case)


async def test_valid_physical_run_continues_when_company_closes_admission(db: AsyncSession) -> None:
    await bind_tenant(db, unit_context(TEST_USER_ID))
    rows = await seed_unit_room_execution(db)
    rows.run.started_at = datetime.now(UTC).replace(tzinfo=None)
    await db.commit()
    case = Case(db, rows, AuthzService(FakeAuthz(), mode="legacy"))
    await case.feature(False)
    await case.reconcile(rows.assignment)
    await db.refresh(rows.run)
    assert (rows.assignment.status, rows.assignment.wait_reason) == ("running", None)
    assert rows.run.status == "running"
    assert rows.run.cancel_requested_at is None
    await _only_original_run(case)


@pytest.mark.parametrize("loss", ["emergency", "retired_agent", "requester_rejoined"])
async def test_held_attempt_cannot_restart_after_authority_loss(
    case: Case, monkeypatch: pytest.MonkeyPatch, loss: str
) -> None:
    rows, db = case.rows, case.db
    assignment = await _queued(case)
    await case.feature(False)
    await case.reconcile(assignment)
    assert assignment.wait_reason == "held"
    if loss == "emergency":
        monkeypatch.setattr(settings, "projects_rooms_enabled", False)
    elif loss == "retired_agent":
        await retire_room_agent(
            db, agent_id=rows.agent.id, org_id=rows.actor.org_id, tenant_id=rows.actor.tenant_id
        )
        await db.commit()
        await db.refresh(rows.roster)
        assert rows.roster.agent_id is None
        assert rows.roster.agent_id_snapshot == assignment.agent_id
    else:
        member = await db.get(OrganizationMember, (rows.actor.org_id, rows.actor.user_id))
        assert member is not None
        member.status = "removed"
        await reconcile_room_members(db, rows.room, authz=case.authz)
        await db.commit()
        member.status = "active"
        await reconcile_room_members(db, rows.room, authz=case.authz)
        await db.commit()
        current_period = await db.scalar(
            select(RoomMemberPeriod.id).where(
                RoomMemberPeriod.room_id == rows.room.id,
                RoomMemberPeriod.user_id == rows.actor.user_id,
                RoomMemberPeriod.ended_at.is_(None),
            )
        )
        assert current_period is not None and current_period != rows.request.member_period_id

    await case.reconcile(assignment)
    assert assignment.status == "canceled"
    if loss == "emergency":
        monkeypatch.setattr(settings, "projects_rooms_enabled", True)
    await case.feature(True)
    await case.reconcile(assignment)
    assert assignment.status == "canceled"
    assert assignment.attempt_no == 2
    attempts = await db.scalar(select(func.count()).select_from(RoomAssignment))
    assert attempts == 2
    await _only_original_run(case)


async def test_emergency_stop_keeps_unconfirmed_external_result_blocked_after_restart(
    db: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    await bind_tenant(db, unit_context(TEST_USER_ID))
    rows = await seed_unit_room_execution(db)
    rows.run.worker_instance_id = "synthetic-owner"
    rows.run.started_at = datetime.now(UTC).replace(tzinfo=None)
    receipt = ConversationRunToolReceipt(
        run_id=rows.run.id,
        tenant_id=rows.actor.tenant_id,
        org_id=rows.actor.org_id,
        owner_generation=1,
        tool_call_id="first-write",
        tool_name="synthetic_write",
        arguments_sha256="a" * 64,
        effect_kind="external_write",
        status="started",
    )
    db.add(receipt)
    await db.commit()
    case = Case(db, rows, AuthzService(FakeAuthz(), mode="legacy"))
    monkeypatch.setattr(settings, "projects_rooms_enabled", False)
    await case.reconcile(rows.assignment)
    assert rows.assignment.wait_reason == "stop"
    await db.refresh(rows.run)
    assert rows.run.status == "canceling"
    assert rows.run.cancellation_acknowledged_at is None

    await transition_run(db, rows.run, "canceled", cancellation_ack_worker_id="synthetic-owner")
    await db.commit()
    await case.reconcile(rows.assignment)
    assert (rows.assignment.status, rows.assignment.wait_reason) == ("waiting", "result_unknown")
    monkeypatch.setattr(settings, "projects_rooms_enabled", True)
    await case.reconcile(rows.assignment)
    assert (rows.assignment.status, rows.assignment.wait_reason) == ("waiting", "result_unknown")
    assert receipt.status == "started"
    await _only_original_run(case)


async def test_accepted_job_that_has_not_started_returns_to_its_own_queue_turn(
    db: AsyncSession,
) -> None:
    await bind_tenant(db, unit_context(TEST_USER_ID))
    rows = await seed_unit_room_execution(db)
    rows.run.status = "queued"
    assert rows.run.started_at is None
    await db.commit()
    case = Case(db, rows, AuthzService(FakeAuthz(), mode="legacy"))
    await case.feature(False)
    await case.reconcile(rows.assignment)
    assert (rows.assignment.status, rows.assignment.wait_reason, rows.assignment.hold_reason) == (
        "waiting",
        "held",
        "turn",
    )
    await case.feature(True)
    await case.reconcile(rows.assignment)
    assert (rows.assignment.status, rows.assignment.wait_reason, rows.assignment.hold_reason) == (
        "queued",
        "turn",
        None,
    )
    await db.refresh(rows.run)
    await db.refresh(rows.input)
    await db.refresh(rows.delivery)
    assert rows.run.status == "queued"
    assert rows.input.run_id == rows.run.id
    assert rows.delivery.input_id == rows.input.id and rows.delivery.status == "accepted"
    await _only_original_run(case)


async def test_authority_service_outage_leaves_existing_hold_for_a_later_recheck(
    case: Case,
) -> None:
    rows = case.rows
    assignment = await _queued(case)
    await case.feature(False)
    await case.reconcile(assignment)
    await case.feature(True)
    unavailable = AuthzService(Unavailable(), mode="enforce")
    with pytest.raises(AppError) as error:
        await reconcile_room_assignment_lifecycle(case.db, assignment.id, authz=unavailable)
    assert error.value.status == 503
    await case.db.rollback()
    await case.db.refresh(assignment)
    assert (assignment.status, assignment.wait_reason, assignment.hold_reason) == (
        "waiting",
        "held",
        "turn",
    )
    room_ref = f"room:{assignment.room_id}"
    agent_ref = f"agent:{assignment.agent_id}"
    case.authz = AuthzService(
        FakeAuthz(allow(("can_view", room_ref), ("can_request", room_ref), ("can_run", agent_ref))),
        mode="enforce",
    )
    await case.reconcile(assignment)
    assert (assignment.status, assignment.wait_reason) == ("queued", "turn")
    await case.db.refresh(rows.run)
    await _only_original_run(case)


@pytest.mark.parametrize("changed", ["policy", "identity"])
async def test_changed_execution_policy_or_identity_cannot_resume_a_held_turn(
    case: Case, changed: str
) -> None:
    assignment = await _queued(case)
    await case.feature(False)
    await case.reconcile(assignment)
    if changed == "identity":
        case.rows.agent.identity_mode = "per_user"
    else:
        case.rows.agent.runtime_policy = {"version": 1, "reference": {"past_conversations": False}}
    await case.db.commit()
    await case.feature(True)
    await case.reconcile(assignment)
    assert assignment.status == "canceled"
    assert assignment.binding_id is None
    assert assignment.identity_mode == "fixed"
    await _only_original_run(case)


async def _reject_room_approval(case: Case, monkeypatch: pytest.MonkeyPatch) -> None:
    rows = case.rows
    approval = rows.approval
    assert approval is not None
    await bind_request_authz(case.authz)

    async def checkpoint(
        db: AsyncSession, run: ConversationRun, context: RoomExecutionContext
    ) -> list[service.PendingInterrupt]:
        assert run.id == rows.run.id and context.assignment_id == rows.assignment.id
        return [service.PendingInterrupt(approval.interrupt_id, APPROVAL_PAYLOAD)]

    monkeypatch.setattr("app.approvals.room_recording.room_checkpoint_interrupts", checkpoint)
    await room_waits.decide_room_approval(
        case.db, approval, decisions=[{"type": "reject"}], actor=rows.actor
    )
    await case.db.commit()


async def test_approval_decided_while_closed_gets_a_queue_turn_on_reopen(
    case: Case, monkeypatch: pytest.MonkeyPatch
) -> None:
    rows = case.rows
    approval = rows.approval
    assert approval is not None
    await case.feature(False)
    await case.reconcile(rows.assignment)
    await _reject_room_approval(case, monkeypatch)
    assert approval.status == "rejected"
    assert rows.assignment.queue_priority == 1
    assert (rows.assignment.status, rows.assignment.wait_reason) == ("waiting", "held")
    await _only_original_run(case)

    await case.feature(True)
    await case.reconcile(rows.assignment)
    assert (rows.assignment.status, rows.assignment.wait_reason) == ("queued", "turn")
    assert rows.assignment.queue_priority == 1
    assert approval.room_resume_encrypted and approval.resumed_run_id is None
    await _only_original_run(case)


@pytest.mark.parametrize("restore_before_sweep", [True, False])
async def test_archived_queued_attempt_remains_canceled_after_the_room_is_restored(
    case: Case, restore_before_sweep: bool
) -> None:
    rows, db = case.rows, case.db
    old = await _queued(case)
    await rooms.set_archived(db, rows.actor, case.authz, rows.room.id, archive=True)
    if not restore_before_sweep:
        await case.reconcile(old)
        assert old.status == "canceled"
    await rooms.set_archived(db, rows.actor, case.authz, rows.room.id, archive=False)
    await case.reconcile(old)
    assert old.status == "canceled"
    assert old.room_work_generation < rows.room.work_generation
    assert rows.room.archived_at is None
    old.is_current = False
    await db.flush()
    fresh = await _new_attempt(
        db,
        rows.actor,
        rows.request,
        rows.task,
        rows.roster,
        rows.agent,
        authz=case.authz,
        attempt_no=3,
        input_version=old.input_version,
    )
    await db.commit()
    await case.reconcile(fresh)
    assert (fresh.status, fresh.wait_reason) == ("queued", "turn")
    assert fresh.room_work_generation == rows.room.work_generation
    await _only_original_run(case)


async def test_archiving_requests_cancellation_of_the_physical_run_even_after_restore(
    db: AsyncSession,
) -> None:
    await bind_tenant(db, unit_context(TEST_USER_ID))
    rows = await seed_unit_room_execution(db)
    rows.run.worker_instance_id = "owner"
    rows.run.started_at = datetime.now(UTC).replace(tzinfo=None)
    await db.commit()
    case = Case(db, rows, AuthzService(FakeAuthz(), mode="legacy"))
    await rooms.set_archived(db, rows.actor, case.authz, rows.room.id, archive=True)
    await rooms.set_archived(db, rows.actor, case.authz, rows.room.id, archive=False)
    await case.reconcile(rows.assignment)
    await db.refresh(rows.run)
    assert (rows.assignment.status, rows.assignment.wait_reason) == ("running", "stop")
    assert rows.run.status == "canceling"
    assert rows.run.cancellation_acknowledged_at is None
    await transition_run(db, rows.run, "canceled", cancellation_ack_worker_id="owner")
    await db.commit()
    await case.reconcile(rows.assignment)
    assert rows.assignment.status == "canceled"
    await _only_original_run(case)


@pytest.mark.parametrize("resume", [False, True])
async def test_dispatch_capacity_wait_that_passes_the_request_deadline_closes_once(
    case: Case, monkeypatch: pytest.MonkeyPatch, resume: bool
) -> None:
    rows = case.rows
    approval = rows.approval
    assert approval is not None
    if resume:
        await _reject_room_approval(case, monkeypatch)
        assignment = rows.assignment
        assert approval.room_resume_encrypted is not None
    else:
        assignment = await _queued(case)
    rows.request.max_concurrent = 0
    await case.db.commit()
    delivery = await dispatch_room_assignment(case.db, assignment.id, authz=case.authz)
    await case.db.commit()
    await case.db.refresh(assignment)
    assert (assignment.status, assignment.wait_reason, assignment.outcome) == (
        "waiting",
        "budget",
        "concurrent_runs",
    )
    rows.request.deadline_at = datetime.now(UTC) - timedelta(seconds=1)
    await case.db.commit()
    await case.reconcile(assignment)
    assert (assignment.status, assignment.wait_reason, assignment.outcome) == (
        "failed",
        None,
        "elapsed",
    )
    await case.db.refresh(delivery)
    if resume:
        assert delivery.status == "accepted"
        await case.db.refresh(approval)
        assert approval.status == "rejected" and approval.room_resume_encrypted is None
        assert approval.resumed_run_id is None
    else:
        assert delivery.status == "failed"
    await case.reconcile(assignment)
    await _only_original_run(case)


async def test_finished_physical_budget_stop_does_not_queue_again_when_limits_relax(
    db: AsyncSession,
) -> None:
    await bind_tenant(db, unit_context(TEST_USER_ID))
    rows = await seed_unit_room_execution(db)
    case = Case(db, rows, AuthzService(FakeAuthz(), mode="legacy"))
    rows.request.max_concurrent = 0
    await db.commit()
    await transition_run(db, rows.run, "failed", error_code="room_budget_concurrent_runs")
    await db.commit()
    rows.request.max_concurrent = 1
    await db.commit()
    await case.reconcile(rows.assignment)
    assert (rows.assignment.status, rows.assignment.wait_reason, rows.assignment.outcome) == (
        "waiting",
        "budget",
        "room_budget_concurrent_runs",
    )
    await _only_original_run(case)
