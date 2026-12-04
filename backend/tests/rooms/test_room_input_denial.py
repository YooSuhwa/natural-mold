"""A prelaunch denial belongs to the exact unclaimed room input and current slot."""

from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from uuid import UUID, uuid4

import pytest
from fastapi import HTTPException
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.authz import denials
from app.conversation_gate.decisions import GateReason, GateRejected
from app.database import SessionTenant, tenant_session
from app.exceptions import AppError
from app.models.conversation import Conversation
from app.models.conversation_run import ConversationRun
from app.models.conversation_run_input import ConversationRunInput
from app.models.organization import OrganizationMember
from app.models.room import Room
from app.models.room_work import RoomAssignment, RoomRequest
from app.models.room_work_execution import RoomDelivery
from app.services import room_work_budget
from app.services.conversation_run_queue_worker import dispatch_next_for_conversation
from app.services.room_agent_bindings import retire_room_agent
from app.services.room_input_denial import release_room_input_budget_hold, settle_room_queue_denial
from app.services.room_work import admit_room_request, dispatch_room_assignment
from app.services.room_work_budget import RoomBudgetExceeded
from app.services.room_work_commands import advance_room_work_command, apply_room_work_command
from app.tenancy import limits
from tests.authz.queue_resource_fixture import queue_resource_sql
from tests.conftest import TestSession
from tests.rooms.direct_work_fixture import DirectWork, make_direct_work
from tests.rooms.room_execution_fixture import seed_unit_room_execution


@dataclass(frozen=True)
class Accepted:
    scene: DirectWork
    assignment_id: UUID
    input_id: UUID


@pytest.fixture
async def accepted(db: AsyncSession) -> Accepted:
    scene = await make_direct_work(db)
    await db.commit()
    request = await admit_room_request(
        db,
        scene.actor,
        message_id=scene.message.id,
        agent_ids=[scene.agents[0].id],
        authz=scene.authz,
    )
    delivery = (
        await db.scalars(select(RoomDelivery).where(RoomDelivery.request_id == request.id))
    ).one()
    assert delivery.status == "accepted" and delivery.input_id is not None
    assert (await db.get_one(RoomAssignment, delivery.assignment_id)).status == "running"
    await db.commit()
    return Accepted(scene, delivery.assignment_id, delivery.input_id)


@pytest.mark.parametrize(
    ("error", "status", "reason", "outcome"),
    [
        (RoomBudgetExceeded("concurrent_runs"), "waiting", "budget", "concurrent_runs"),
        (RoomBudgetExceeded("room_spend"), "waiting", "budget", "room_spend"),
        (denials.quota_exceeded("concurrent_runs", "tenant"), "queued", "turn", "concurrent_runs"),
        (denials.quota_exceeded("weekly_spend", "user"), "waiting", "budget", "weekly_spend"),
        (denials.quota_exceeded("monthly_spend", "agent"), "waiting", "budget", "monthly_spend"),
        (denials.quota_exceeded("rate", "tenant"), "queued", "turn", "rate"),
        (denials.authz_unavailable(), "queued", "turn", "authz_unavailable"),
        (denials.not_found(), "queued", "turn", "authority_recheck"),
    ],
)
async def test_prelaunch_denial_releases_slot_preserving_accepted_input(
    accepted: Accepted, error: AppError | HTTPException, status: str, reason: str, outcome: str
) -> None:
    async with tenant_session(accepted.scene.actor, maker=TestSession) as worker:
        with queue_resource_sql(worker) as statements:
            await settle_room_queue_denial(worker, accepted.input_id, error)
        assert all(
            "input_payload" not in sql and "room_messages.body" not in sql for sql in statements
        )
        await worker.commit()

    async with tenant_session(accepted.scene.actor, maker=TestSession) as worker:
        assignment = await worker.get_one(RoomAssignment, accepted.assignment_id)
        expected = (status, reason, f"prelaunch_{outcome}")
        assert (assignment.status, assignment.wait_reason, assignment.outcome) == expected
        # A second report from before this worker released the slot cannot change its reason.
        await settle_room_queue_denial(worker, accepted.input_id, RoomBudgetExceeded("elapsed"))
        await worker.commit()
        await worker.refresh(assignment)
        assert (assignment.status, assignment.wait_reason, assignment.outcome) == expected
        queued = await worker.get_one(ConversationRunInput, accepted.input_id)
        assert (queued.status, queued.run_id) == ("pending", None)
        assert await worker.scalar(select(func.count()).select_from(ConversationRun)) == 0
        assert list(await worker.scalars(select(RoomDelivery.input_id))) == [accepted.input_id]


async def test_budget_hold_revalidates_limit_before_requeue(accepted: Accepted) -> None:
    async with tenant_session(accepted.scene.actor, maker=TestSession) as db:
        assignment = await db.get_one(RoomAssignment, accepted.assignment_id)
        room = await db.get_one(Room, assignment.room_id)
        room.spend_cap_usd = Decimal(0)
        await db.commit()
        await settle_room_queue_denial(db, accepted.input_id, RoomBudgetExceeded("room_spend"))
        await db.commit()
        await release_room_input_budget_hold(db, assignment)
        await db.commit()
        await db.refresh(assignment)
        assert (assignment.status, assignment.wait_reason) == ("waiting", "budget")

        room.spend_cap_usd = None
        await db.commit()
        await release_room_input_budget_hold(db, assignment)
        await db.commit()
        await db.refresh(assignment)
        assert (assignment.status, assignment.wait_reason, assignment.outcome) == (
            "queued",
            "turn",
            None,
        )
        assert await db.scalar(select(func.count()).select_from(ConversationRun)) == 0


@pytest.mark.parametrize("weekly_first", [True, False], ids=["weekly", "monthly"])
async def test_member_spend_hold_tracks_current_reason_until_recovered(
    accepted: Accepted, weekly_first: bool
) -> None:
    actor = accepted.scene.actor
    async with tenant_session(actor, maker=TestSession) as db:
        member = await db.get_one(OrganizationMember, (actor.org_id, actor.user_id))
        assignment = await db.get_one(RoomAssignment, accepted.assignment_id)
        subject = limits.Subject(actor.tenant_id, actor.org_id, actor.user_id, assignment.agent_id)
        for i, weekly in enumerate((weekly_first, not weekly_first)):
            member.weekly_spend_limit = Decimal(0) if weekly else None
            member.monthly_spend_limit = None if weekly else Decimal(0)
            await db.commit()
            limits.reset_cache()
            if i == 0:
                with pytest.raises(AppError) as denial:
                    await limits.UsageLimits.check(db, subject)
                await settle_room_queue_denial(db, accepted.input_id, denial.value)
            assert not await release_room_input_budget_hold(db, assignment)
            await db.commit()
            await db.refresh(assignment)
            reason = "prelaunch_weekly_spend" if weekly else "prelaunch_monthly_spend"
            assert (assignment.status, assignment.wait_reason, assignment.outcome) == (
                "waiting",
                "budget",
                reason,
            )
            assert await db.scalar(select(func.count()).select_from(ConversationRun)) == 0
        member.weekly_spend_limit = member.monthly_spend_limit = None
        await db.commit()
        limits.reset_cache()
        assert await release_room_input_budget_hold(db, assignment)
        await db.commit()
        assert (assignment.status, assignment.wait_reason, assignment.outcome) == (
            "queued",
            "turn",
            None,
        )
        assert (await db.get_one(ConversationRunInput, accepted.input_id)).run_id is None
    limits.reset_cache()


@pytest.mark.parametrize("reason", ["elapsed", "run_limit", "request_spend"])
@pytest.mark.parametrize("initial_denial", [True, False])
async def test_exhausted_request_retires_accepted_input(
    accepted: Accepted, reason: str, initial_denial: bool
) -> None:
    async with tenant_session(accepted.scene.actor, maker=TestSession) as db:
        assignment = await db.get_one(RoomAssignment, accepted.assignment_id)
        if initial_denial:
            await settle_room_queue_denial(db, accepted.input_id, RoomBudgetExceeded(reason))
        else:
            await settle_room_queue_denial(
                db, accepted.input_id, RoomBudgetExceeded("concurrent_runs")
            )
            await db.commit()
            request = await db.get_one(RoomRequest, assignment.request_id)
            if reason == "elapsed":
                request.deadline_at = datetime.now(UTC) - timedelta(seconds=1)
            elif reason == "run_limit":
                request.max_runs = 0
            else:
                request.max_cost_usd = Decimal(0)
            await db.commit()
            await release_room_input_budget_hold(db, assignment)
        await db.commit()
        await db.refresh(assignment)
        assert (assignment.status, assignment.wait_reason, assignment.outcome) == (
            "failed",
            None,
            f"prelaunch_{reason}",
        )
        queued = await db.get_one(ConversationRunInput, accepted.input_id)
        assert (queued.status, queued.run_id) == ("canceled", None)
        assert list(await db.scalars(select(RoomDelivery.input_id))) == [accepted.input_id]
        assert not await release_room_input_budget_hold(db, assignment)
        assert await db.scalar(select(func.count()).select_from(ConversationRun)) == 0


async def test_dispatch_rolls_back_a_partial_run_before_recording_denial(
    accepted: Accepted, db: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    queued = await db.get_one(ConversationRunInput, accepted.input_id)
    partial_runs: list[UUID] = []

    async def refuse_at_reservation(
        session: AsyncSession,
        assignment: RoomAssignment,
        run: ConversationRun,
        *,
        input_id: UUID,
    ) -> None:
        assert await session.get_one(ConversationRun, run.id) is run
        assert (await session.get_one(ConversationRunInput, input_id)).run_id == run.id
        partial_runs.append(run.id)
        raise RoomBudgetExceeded("concurrent_runs")

    monkeypatch.setattr(room_work_budget, "reserve_room_run_budget", refuse_at_reservation)
    assert await dispatch_next_for_conversation(queued.conversation_id) is None
    assert len(partial_runs) == 1
    assert await db.get(ConversationRun, partial_runs[0]) is None
    await db.refresh(queued)
    assert (queued.status, queued.run_id) == ("pending", None)
    assignment = await db.get_one(RoomAssignment, accepted.assignment_id, populate_existing=True)
    assert (assignment.status, assignment.outcome) == ("waiting", "prelaunch_concurrent_runs")
    async with tenant_session(accepted.scene.actor, maker=TestSession) as worker:
        held = await worker.get_one(RoomAssignment, accepted.assignment_id)
        assert await release_room_input_budget_hold(worker, held)
        await worker.commit()

    receipt = await dispatch_room_assignment(db, accepted.assignment_id, authz=accepted.scene.authz)
    assert receipt.input_id == queued.id
    assert assignment.status == "running"
    assert await db.scalar(select(func.count()).select_from(ConversationRunInput)) == 1


@pytest.mark.parametrize("reason", [GateReason.STALE_POLICY, GateReason.INVALID_ADMISSION])
async def test_rejected_gate_receipt_retires_only_its_pending_input(
    accepted: Accepted, reason: GateReason
) -> None:
    async with tenant_session(accepted.scene.actor, maker=TestSession) as db:
        with queue_resource_sql(db) as statements:
            await settle_room_queue_denial(db, accepted.input_id, GateRejected(reason))
        assert all(
            "input_payload" not in sql and "room_messages.body" not in sql for sql in statements
        )
        await db.commit()
        assignment = await db.get_one(RoomAssignment, accepted.assignment_id)
        queued = await db.get_one(ConversationRunInput, accepted.input_id)
        assert (assignment.status, assignment.outcome) == (
            "rejected",
            f"prelaunch_{reason.name.lower()}",
        )
        assert (queued.status, queued.run_id) == ("canceled", None)
        assert await db.scalar(select(func.count()).select_from(ConversationRun)) == 0


async def test_foreign_tenant_cannot_release_another_company_slot(accepted: Accepted) -> None:
    scope = SessionTenant(tenant_id=uuid4(), user_id=accepted.scene.actor.user_id)
    async with tenant_session(scope, maker=TestSession) as worker:
        await settle_room_queue_denial(worker, accepted.input_id, RoomBudgetExceeded("run_limit"))
        await worker.commit()
    async with tenant_session(accepted.scene.actor, maker=TestSession) as owner:
        assignment = await owner.get_one(RoomAssignment, accepted.assignment_id)
        assert (assignment.status, assignment.wait_reason, assignment.outcome) == (
            "running",
            None,
            None,
        )


async def test_worker_rechecks_removed_invitation_for_the_accepted_input(
    accepted: Accepted,
) -> None:
    actor = accepted.scene.actor
    async with tenant_session(actor, maker=TestSession) as db:
        await retire_room_agent(
            db, tenant_id=actor.tenant_id, org_id=actor.org_id, agent_id=accepted.scene.agents[0].id
        )
        await db.commit()
        queued = await db.get_one(ConversationRunInput, accepted.input_id)
        assert await dispatch_next_for_conversation(queued.conversation_id) is None
        assignment = await db.get_one(RoomAssignment, accepted.assignment_id)
        await db.refresh(queued)
        assert (assignment.status, assignment.outcome) == ("rejected", "prelaunch_admission_denied")
        assert queued.status == "canceled"
        assert await db.scalar(select(func.count()).select_from(ConversationRun)) == 0


async def test_unbound_private_input_cannot_release_another_slot(accepted: Accepted) -> None:
    actor = accepted.scene.actor
    agent = accepted.scene.agents[0]
    async with tenant_session(actor, maker=TestSession) as db:
        private = Conversation(
            tenant_id=actor.tenant_id,
            org_id=actor.org_id,
            user_id=actor.user_id,
            agent_id=agent.id,
            agent_name_snapshot=agent.name,
            source="ui",
            last_activity_at=datetime.now(UTC),
        )
        db.add(private)
        await db.flush()
        admitted = await db.get_one(ConversationRunInput, accepted.input_id)
        unrelated = ConversationRunInput(
            conversation_id=private.id,
            user_id=actor.user_id,
            agent_id=agent.id,
            source="chat",
            client_request_id=admitted.client_request_id,
            position=1,
            sender_task_id=admitted.sender_task_id,
            delivery_key=admitted.delivery_key,
            input_payload={"room_assignment_id": str(accepted.assignment_id)},
        )
        db.add(unrelated)
        await db.commit()
        with queue_resource_sql(db) as statements:
            await settle_room_queue_denial(db, unrelated.id, denials.authz_unavailable())
        assert all("input_payload" not in sql for sql in statements)
        await db.commit()
        assignment = await db.get_one(RoomAssignment, accepted.assignment_id)
        assert (assignment.status, assignment.wait_reason) == ("running", None)


async def test_denial_after_worker_claim_cannot_release_slot(db: AsyncSession) -> None:
    rows = await seed_unit_room_execution(db)
    await db.commit()
    async with tenant_session(rows.actor, maker=TestSession) as worker:
        await settle_room_queue_denial(worker, rows.input.id, RoomBudgetExceeded("run_limit"))
        await worker.commit()
    await db.refresh(rows.assignment)
    await db.refresh(rows.input)
    assert (rows.assignment.status, rows.assignment.wait_reason) == ("running", None)
    assert (rows.input.status, rows.input.run_id) == ("claimed", rows.run.id)


async def test_late_denial_after_retry_cannot_release_successor_slot(accepted: Accepted) -> None:
    scene = accepted.scene
    async with tenant_session(scene.actor, maker=TestSession) as db:
        await settle_room_queue_denial(
            db, accepted.input_id, GateRejected(GateReason.INVALID_ADMISSION)
        )
        await db.commit()
        original = await db.get_one(RoomAssignment, accepted.assignment_id)
        retry = await apply_room_work_command(
            db,
            scene.actor,
            scene.room.id,
            original.task_id,
            expected_assignment_id=original.id,
            operation="retry",
            client_request_id=uuid4(),
            authz=scene.authz,
        )
        await db.commit()
        await advance_room_work_command(db, retry.id, authz=scene.authz)
        await db.commit()
        successor = (
            await db.scalars(
                select(RoomAssignment).where(
                    RoomAssignment.task_id == original.task_id, RoomAssignment.is_current
                )
            )
        ).one()
        assert successor.id != original.id
        assert successor.binding_id == original.binding_id
        await settle_room_queue_denial(db, accepted.input_id, RoomBudgetExceeded("elapsed"))
        await db.commit()
        await db.refresh(successor)
        assert (successor.status, successor.wait_reason) == ("running", None)
