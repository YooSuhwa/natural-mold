"""Independent workers cannot race the last request run or an unsettled room charge."""

import asyncio
from collections.abc import AsyncIterator, Callable, Coroutine, Iterator
from uuid import UUID

import pytest
from sqlalchemy import delete, func, select, text, update
from sqlalchemy.engine import Connection
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from app.config import settings
from app.database import SessionTenant, tenant_session
from app.feature_settings import PROJECTS_ROOMS, ROOM_ALLOW_UNMEASURED_COST, with_feature
from app.models import Agent, ConversationRun, ConversationRunInput, Model
from app.models.organization import Tenant
from app.models.room_work import RoomAssignment, RoomRequest
from app.models.room_work_execution import RoomAssignmentRun
from app.services.room_work_budget import (
    RoomBudgetExceeded,
    check_dispatch_budget,
    reserve_room_run_budget,
)
from tests.authz.i06_rls_lab import RlsLab, async_url, rls_lab
from tests.integration.room_work_graph import insert_work_graph
from tests.integration.test_room_grant_period_concurrency import commit_after_lock_wait


@pytest.fixture(scope="module")
def lab() -> Iterator[RlsLab]:
    with rls_lab() as database:
        yield database


@pytest.fixture
async def sessions(
    lab: RlsLab, monkeypatch: pytest.MonkeyPatch
) -> AsyncIterator[async_sessionmaker[AsyncSession]]:
    monkeypatch.setattr(settings, "db_rls_enabled", True)
    engine = create_async_engine(async_url(lab.app_url))
    try:
        yield async_sessionmaker(engine, expire_on_commit=False)
    finally:
        await engine.dispose()


async def _race(
    sessions: async_sessionmaker[AsyncSession],
    first: dict[str, UUID],
    other: dict[str, UUID],
    operation: Callable[[AsyncSession, dict[str, UUID]], Coroutine[None, None, None]],
    expected_reason: str,
) -> None:
    actor = SessionTenant(first["tenants"], first["users"])
    async with (
        tenant_session(actor, maker=sessions) as holder,
        tenant_session(actor, maker=sessions) as waiter,
    ):
        await operation(holder, first)
        waiter_pid = await waiter.scalar(text("SELECT pg_backend_pid()"))
        assert isinstance(waiter_pid, int)
        competing = asyncio.create_task(operation(waiter, other))
        with pytest.raises(RoomBudgetExceeded) as refused:
            await commit_after_lock_wait(holder, waiter_pid, competing)
        assert refused.value.reason == expected_reason
        await waiter.rollback()


def _unclaim(db: Connection, ids: dict[str, UUID]) -> None:
    """Return the graph to its pre-claim state, with delivery and pending input committed."""
    db.execute(delete(RoomAssignmentRun).where(RoomAssignmentRun.id == ids["room_assignment_runs"]))
    db.execute(
        update(RoomAssignment)
        .where(RoomAssignment.id == ids["room_assignments"])
        .values(status="running", wait_reason=None)
    )
    db.execute(
        update(ConversationRunInput)
        .where(ConversationRunInput.id == ids["conversation_run_inputs"])
        .values(status="pending", run_id=None, source="chat")
    )
    db.execute(delete(ConversationRun).where(ConversationRun.id == ids["conversation_runs"]))
    db.execute(
        update(RoomRequest)
        .where(RoomRequest.id == ids["room_requests"])
        .values(run_count=0, auto_run_streak=0, initial_input_consumed=False)
    )


async def _claim(db: AsyncSession, ids: dict[str, UUID]) -> None:
    assignment = await db.get(RoomAssignment, ids["room_assignments"])
    queued = await db.get(ConversationRunInput, ids["conversation_run_inputs"])
    assert assignment is not None and queued is not None
    run = ConversationRun(
        id=ids["conversation_runs"],
        tenant_id=ids["tenants"],
        org_id=ids["organizations"],
        user_id=ids["users"],
        agent_id=ids["agents"],
        conversation_id=ids["conversations"],
        source="chat",
        run_source="CHAT",
        status="running",
        is_active=True,
    )
    db.add(run)
    await db.flush()
    queued.run_id = run.id
    queued.status = "claimed"
    await db.flush()
    await reserve_room_run_budget(db, assignment, run, input_id=queued.id)


@pytest.mark.parametrize(
    ("shared_request", "expected_reason"),
    [(True, "run_limit"), (False, "unmeasured_spend")],
    ids=["last-run-across-assignees", "strict-unsettled-cost-across-requests"],
)
async def test_overlapping_room_run_admission(
    lab: RlsLab,
    sessions: async_sessionmaker[AsyncSession],
    shared_request: bool,
    expected_reason: str,
) -> None:
    with lab.admin.begin() as seed:
        first = insert_work_graph(seed, lab.tenant_a)
        if shared_request:
            other = insert_work_graph(seed, lab.tenant_a, same_request=first)
            seed.execute(
                update(RoomRequest)
                .where(RoomRequest.id == first["room_requests"])
                .values(max_runs=1)
            )
        else:
            other = insert_work_graph(seed, lab.tenant_a, same_room=first)
            # Both assignees have an explicit pre-call quote. The still-unsettled
            # first run is the only reason to hold the second one.
            models = select(Agent.model_id).where(Agent.id.in_((first["agents"], other["agents"])))
            seed.execute(
                update(Model)
                .where(Model.id.in_(models))
                .values(cost_per_input_token=0, cost_per_output_token=0)
            )
        tenant_features = with_feature({}, PROJECTS_ROOMS, True)
        seed.execute(
            update(Tenant)
            .where(Tenant.id == lab.tenant_a)
            .values(
                settings=with_feature(tenant_features, ROOM_ALLOW_UNMEASURED_COST, shared_request)
            )
        )
        _unclaim(seed, first)
        _unclaim(seed, other)
        assert first["rooms"] == other["rooms"] and first["agents"] != other["agents"]
        assert (first["room_requests"] == other["room_requests"]) is shared_request

    await _race(sessions, first, other, _claim, expected_reason)
    actor = SessionTenant(lab.tenant_a, first["users"])
    async with tenant_session(actor, maker=sessions) as read:
        assert (
            await read.scalar(
                select(func.count())
                .select_from(RoomAssignmentRun)
                .where(RoomAssignmentRun.room_id == first["rooms"])
            )
            == 1
        )
        winner_request = await read.get(RoomRequest, first["room_requests"])
        assert winner_request is not None and winner_request.run_count == 1
        assert winner_request.initial_input_consumed
        if not shared_request:
            denied_request = await read.get(RoomRequest, other["room_requests"])
            assert denied_request is not None and denied_request.run_count == 0
            assert not denied_request.initial_input_consumed
        assert await read.get(ConversationRun, first["conversation_runs"]) is not None
        assert await read.get(ConversationRun, other["conversation_runs"]) is None
        queued = await read.get(ConversationRunInput, other["conversation_run_inputs"])
        assert queued is not None and queued.status == "pending" and queued.run_id is None


async def test_competing_targets_consume_the_original_message_once(
    lab: RlsLab, sessions: async_sessionmaker[AsyncSession]
) -> None:
    with lab.admin.begin() as seed:
        first = insert_work_graph(seed, lab.tenant_a)
        second = insert_work_graph(seed, lab.tenant_a, same_request=first)
        _unclaim(seed, first)
        _unclaim(seed, second)
        seed.execute(
            update(Tenant)
            .where(Tenant.id == lab.tenant_a)
            .values(
                settings=with_feature(
                    with_feature({}, PROJECTS_ROOMS, True), ROOM_ALLOW_UNMEASURED_COST, True
                )
            )
        )

    actor = SessionTenant(first["tenants"], first["users"])
    async with (
        tenant_session(actor, maker=sessions) as holder,
        tenant_session(actor, maker=sessions) as waiter,
    ):
        await _claim(holder, first)
        waiter_pid = await waiter.scalar(text("SELECT pg_backend_pid()"))
        assert isinstance(waiter_pid, int)
        await commit_after_lock_wait(
            holder, waiter_pid, asyncio.create_task(_claim(waiter, second))
        )
        await waiter.commit()

    async with tenant_session(actor, maker=sessions) as read:
        request = await read.get(RoomRequest, first["room_requests"])
        assert request is not None and request.initial_input_consumed
        assert (request.run_count, request.auto_run_streak) == (2, 0)
        claims = await read.execute(
            select(RoomAssignmentRun.run_id, RoomAssignmentRun.turn_kind)
            .where(RoomAssignmentRun.request_id == request.id)
            .order_by(RoomAssignmentRun.request_run_number)
        )
        assert claims.tuples().all() == [
            (first["conversation_runs"], "requester"),
            (second["conversation_runs"], "continuation"),
        ]


async def test_two_waiting_assignees_cannot_both_take_last_request_slot(
    lab: RlsLab, sessions: async_sessionmaker[AsyncSession]
) -> None:
    with lab.admin.begin() as seed:
        first = insert_work_graph(seed, lab.tenant_b)
        other = insert_work_graph(seed, lab.tenant_b, same_request=first)
        seed.execute(
            update(RoomRequest)
            .where(RoomRequest.id == first["room_requests"])
            .values(max_concurrent=1)
        )
        seed.execute(
            update(Tenant)
            .where(Tenant.id == lab.tenant_b)
            .values(settings=with_feature({}, PROJECTS_ROOMS, True))
        )

    async def take_slot(db: AsyncSession, ids: dict[str, UUID]) -> None:
        request = await db.get(RoomRequest, ids["room_requests"])
        assignment = await db.get(RoomAssignment, ids["room_assignments"])
        assert request is not None and assignment is not None and assignment.status == "waiting"
        await check_dispatch_budget(db, request, assignment_id=assignment.id)
        assignment.status = "running"
        assignment.wait_reason = None
        await db.flush()

    await _race(sessions, first, other, take_slot, "concurrent_runs")
    actor = SessionTenant(lab.tenant_b, first["users"])
    async with tenant_session(actor, maker=sessions) as read:
        states = dict(
            (
                await read.execute(
                    select(RoomAssignment.id, RoomAssignment.status).where(
                        RoomAssignment.request_id == first["room_requests"]
                    )
                )
            )
            .tuples()
            .all()
        )
        assert states == {
            first["room_assignments"]: "running",
            other["room_assignments"]: "waiting",
        }


async def test_another_room_can_admit_while_a_run_claim_is_uncommitted(
    lab: RlsLab, sessions: async_sessionmaker[AsyncSession]
) -> None:
    with lab.admin.begin() as seed:
        first = insert_work_graph(seed, lab.tenant_b)
        other = insert_work_graph(seed, lab.tenant_b, same_actor=first)
        seed.execute(
            update(Tenant)
            .where(Tenant.id == lab.tenant_b)
            .values(settings=with_feature({}, PROJECTS_ROOMS, True))
        )
        for graph in (first, other):
            _unclaim(seed, graph)
        assert first["rooms"] != other["rooms"] and first["agents"] == other["agents"]

    actor = SessionTenant(lab.tenant_b, first["users"])
    async with (
        tenant_session(actor, maker=sessions) as holder,
        tenant_session(actor, maker=sessions) as parallel,
    ):
        await _claim(holder, first)
        async with asyncio.timeout(10):
            await _claim(parallel, other)
            await parallel.commit()
        await holder.rollback()

    async with tenant_session(actor, maker=sessions) as read:
        assert await read.get(ConversationRun, first["conversation_runs"]) is None
        assert await read.get(ConversationRun, other["conversation_runs"]) is not None
