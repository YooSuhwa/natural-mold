"""Verify shared request limits at real admission, delivery, worker and model boundaries."""

# ruff: noqa: S101 -- assertions are the acceptance contract.

from __future__ import annotations

import asyncio
import os
from collections.abc import Awaitable
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import TYPE_CHECKING
from uuid import UUID

from room_http import checked
from sqlalchemy import select
from work_limit_cutoff import verify_cutoff
from work_limit_turns import verify_turns
from work_runtime_observer import observations_for

from app.feature_settings import (
    ROOM_ALLOW_UNMEASURED_COST,
    ROOM_MAX_ASSIGNMENTS,
    ROOM_MAX_AUTO_RUNS,
    ROOM_MAX_CONCURRENT_RUNS,
    ROOM_MAX_RUNS,
)
from app.models.conversation_run import ConversationRun
from app.models.room import Room
from app.models.room_work import RoomAssignment, RoomRequest
from app.models.room_work_execution import RoomAssignmentRun, RoomDelivery
from app.services.conversation_run_queue_worker import dispatch_next_for_conversation
from app.services.room_usage import room_spend
from app.services.room_work import dispatch_room_assignment
from app.services.room_work_budget import RoomBudgetExceeded

if TYPE_CHECKING:
    from work_fixtures import WorkFixture
    from work_processes import WorkProcesses


async def set_policy(fx: WorkFixture, key: str, value: str | bool) -> None:
    path = f"/api/orgs/{fx.org_id}/features"
    async with fx.client("manager") as manager:
        previous = await checked(manager, "GET", path, 200)
        await checked(
            manager,
            "PUT",
            f"{path}/{key}",
            200,
            json={"value": value},
            headers={"If-Match": previous.headers["etag"]},
        )
        current = (await checked(manager, "GET", path, 200)).json()
    [row] = [r for r in current["features"] + current["limits"] if r["key"] == key]
    assert row["value"] == value
    assert row["stored"] == value


async def refused(call: Awaitable[object], reason: str) -> None:
    try:
        await call
    except RoomBudgetExceeded as error:
        observed = (error.status_code, error.reason)
    else:
        raise AssertionError(f"Expected room budget to refuse {reason}")
    assert observed == (409, reason)


async def dispatch(fx: WorkFixture, assignment: UUID) -> RoomDelivery:
    async with fx.db() as db:
        return await dispatch_room_assignment(db, assignment)


async def completed(fx: WorkFixture, root: UUID) -> UUID:
    query = (
        select(ConversationRun.id, ConversationRun.status, RoomAssignment.status)
        .join(RoomAssignmentRun, RoomAssignmentRun.run_id == ConversationRun.id)
        .join(RoomAssignment, RoomAssignment.id == RoomAssignmentRun.assignment_id)
        .where(RoomAssignmentRun.request_id == root)
    )
    last = []
    try:
        async with asyncio.timeout(100):
            while True:
                async with fx.db() as db:
                    last = list(await db.execute(query))
                assert len(last) <= 1, "Budget admitted more than one physical run"
                if last:
                    run_id, outcome, assignment = last[0]
                    if outcome in {
                        "failed",
                        "canceled",
                        "stale",
                    }:
                        raise AssertionError(
                            f"Control run was {outcome}; assignment was {assignment}"
                        )
                    if outcome == assignment == "completed":
                        return run_id
                await asyncio.sleep(0.25)
    except TimeoutError as error:
        raise AssertionError(
            f"Timed out waiting for a completed budget run; last={last}"
        ) from error


async def _price(fx: WorkFixture, root_id: UUID) -> Decimal:
    async with fx.db() as db:
        spend = await room_spend(db, room_id=fx.room_id, request_id=root_id)
        assert (spend.total_tokens, spend.priced_usd) == (42, Decimal("0.00054")), spend
        assert spend.unpriced_count == spend.pending_count == 0
        return spend.priced_usd


async def _bounded_delivery(
    fx: WorkFixture,
    root_id: UUID,
    assignment_id: UUID,
    reason: str,
    *,
    price: Decimal | None = None,
) -> None:
    # Each trial uses the same pristine pending target. A savepoint restores the
    # policy and assignment after the production dispatcher materializes its decision.
    async with fx.db() as db:
        trial = await db.begin_nested()
        try:
            root = await db.get_one(RoomRequest, root_id)
            if reason == "elapsed":
                root.deadline_at = datetime.now(UTC) - timedelta(seconds=1)
            elif reason == "request_spend":
                root.max_cost_usd = price
            elif reason == "room_spend":
                room = await db.get_one(Room, fx.room_id)
                room.spend_cap_usd = price
            elif reason not in {"run_limit", "concurrent_runs"}:
                raise ValueError("Unrecognized budget trial")
            await db.flush()
            delivery = await dispatch_room_assignment(db, assignment_id)
            assignment = await db.get_one(RoomAssignment, assignment_id)
            assert assignment.outcome == reason
            assert delivery.input_id is None
            if reason in {"room_spend", "concurrent_runs"}:
                assert (assignment.status, assignment.wait_reason, delivery.status) == (
                    "waiting",
                    "budget",
                    "pending",
                )
            else:
                assert (assignment.status, assignment.wait_reason, delivery.status) == (
                    "failed",
                    None,
                    "failed",
                )
        finally:
            await trial.rollback()


async def _launch(delivery: RoomDelivery) -> None:
    # Select the real API queue dispatcher's target while its background sweep is
    # paused so the other pending slot can be tested under four independent limits.
    assert delivery.conversation_id is not None
    input_row = await dispatch_next_for_conversation(delivery.conversation_id)
    assert input_row is not None
    assert input_row.id == delivery.input_id


async def _strict_quote(fx: WorkFixture) -> dict:
    # Positive and negative use the same priced model, same agent and same observed marker.
    loose = await fx.sibling_room()
    strict = await fx.sibling_room()
    await fx.configure_script(fx.agent_c, "E2E_ROOMS_BUDGET_QUOTE")
    directory = Path(os.environ["ROOMS_WORK_OBSERVATIONS"])
    baseline = len(observations_for(directory, "budget_quote"))

    async def submit(room: WorkFixture) -> RoomRequest:
        agents = [room.agent_c]
        return await room.admit(await room.approved(agent_ids=agents), agents)

    control = await submit(loose)
    await completed(loose, control.id)
    allowed = observations_for(directory, "budget_quote")[baseline:]
    assert allowed
    assert all(row["process"] == "app.jobs.worker" for row in allowed)
    await set_policy(strict, ROOM_ALLOW_UNMEASURED_COST, False)
    try:
        blocked = await submit(strict)
        async with strict.db() as db:
            assignment, delivery = (
                await db.execute(
                    select(RoomAssignment, RoomDelivery)
                    .join(RoomDelivery, RoomDelivery.assignment_id == RoomAssignment.id)
                    .where(RoomAssignment.request_id == blocked.id)
                )
            ).one()
            assert (assignment.status, assignment.wait_reason, assignment.outcome) == (
                "waiting",
                "budget",
                "unquoted_model",
            )
            assert delivery.status == "pending"
            assert delivery.input_id is None
            assert (
                await db.scalar(
                    select(RoomAssignmentRun.id).where(RoomAssignmentRun.request_id == blocked.id)
                )
                is None
            )
            cost = await room_spend(db, room_id=strict.room_id, request_id=blocked.id)
            assert (
                cost.priced_usd,
                cost.total_tokens,
                cost.unpriced_count,
                cost.pending_count,
            ) == (0, 0, 0, 0)
            prior = await room_spend(db, room_id=loose.room_id, request_id=control.id)
            assert prior.unpriced_count == 1
        assert len(observations_for(directory, "budget_quote")) == baseline + len(allowed)
        following = await loose.approved(agent_ids=[loose.agent_c])
        await refused(loose.admit(following, [loose.agent_c]), "unmeasured_spend")
        async with loose.db() as db:
            assert (
                await db.scalar(select(RoomRequest.id).where(RoomRequest.message_id == following))
                is None
            )
    finally:
        await set_policy(strict, ROOM_ALLOW_UNMEASURED_COST, True)
    resumed = await completed(strict, blocked.id)
    assert len(observations_for(directory, "budget_quote")) > baseline + len(allowed)
    return {
        "priced_control_provider_entries": len(allowed),
        "strict_provider_entries": 0,
        "strict_assignment_wait_reason": "budget",
        "strict_physical_runs_before_release": 0,
        "released_physical_run": str(resumed),
        "unmeasured_prior_runs": prior.unpriced_count,
        "next_request_admitted_with_unmeasured_prior": False,
    }


async def verify(fixture: WorkFixture, workers: WorkProcesses) -> dict:
    fx = fixture
    targets = [fx.agent_a, fx.agent_b]
    for agent in targets:
        await fx.configure_script(agent, "E2E_TOKEN_USAGE_STREAM")
    await set_policy(fx, ROOM_MAX_ASSIGNMENTS, "1")
    message = await fx.approved(agent_ids=targets)
    await refused(fx.admit(message, targets), "assignment_limit")
    async with fx.db() as db:
        assert (
            await db.scalar(select(RoomRequest.id).where(RoomRequest.message_id == message)) is None
        )

    for key, value in (
        (ROOM_MAX_ASSIGNMENTS, "2"),
        (ROOM_MAX_CONCURRENT_RUNS, "1"),
        (ROOM_MAX_RUNS, "2"),
        (ROOM_MAX_AUTO_RUNS, "1"),
    ):
        await set_policy(fx, key, value)

    await workers.start()
    await workers.stop_api()
    try:
        root = await fx.admit(message, targets)
        assert (
            root.max_assignments,
            root.max_concurrent,
            root.max_runs,
            root.max_auto_streak,
        ) == (2, 1, 2, 1)
        async with fx.db() as db:
            rows = await db.execute(
                select(RoomAssignment.agent_id, RoomAssignment.id).where(
                    RoomAssignment.request_id == root.id
                )
            )
            ids = dict(rows.tuples().all())
        first, waiting = ids[fx.agent_a], ids[fx.agent_b]
        await _bounded_delivery(fx, root.id, waiting, "elapsed")
        delivered = await dispatch(fx, first)
        assert delivered.status == "accepted"
        assert delivered.input_id is not None
        await _bounded_delivery(fx, root.id, waiting, "concurrent_runs")
        async with fx.db() as db:
            saved = await db.get_one(RoomRequest, root.id)
            saved.max_runs = 1
        await _launch(delivered)
        first_run = await completed(fx, root.id)
        await _bounded_delivery(fx, root.id, waiting, "run_limit")
        paid = await _price(fx, root.id)
        async with fx.db() as db:
            saved = await db.get_one(RoomRequest, root.id)
            assert saved.auto_run_streak == 0
            link = (
                await db.scalars(
                    select(RoomAssignmentRun).where(RoomAssignmentRun.request_id == root.id)
                )
            ).one()
            assert link.run_id == first_run
            assert link.request_run_number == 1
        await _bounded_delivery(fx, root.id, waiting, "request_spend", price=paid)
        new_message = await fx.approved(agent_ids=[fx.agent_a])
        fresh = await fx.admit(new_message, [fx.agent_a])
        assert fresh.id != root.id
        assert fresh.auto_run_streak == 0
        async with fx.db() as db:
            delivery = (
                await db.scalars(select(RoomDelivery).where(RoomDelivery.request_id == fresh.id))
            ).one()
        await _launch(delivery)
        second_run = await completed(fx, fresh.id)
        assert first_run != second_run
        await _price(fx, fresh.id)
        await _bounded_delivery(fx, root.id, waiting, "room_spend", price=2 * paid)
        # Commit the actual exhaustion outcome and check it again after opening the scheduler.
        refused_delivery = await dispatch(fx, waiting)
        assert refused_delivery.input_id is None
        async with fx.db() as db:
            refused_assignment = await db.get_one(RoomAssignment, waiting)
            assert (refused_assignment.status, refused_assignment.outcome) == (
                "failed",
                "run_limit",
            )
        assert (await fx.admit(message, targets)).id == root.id
        async with fx.db() as db:
            all_spend = await room_spend(db, room_id=fx.room_id)
            assert all_spend.priced_usd == paid * 2
            assert all_spend.total_tokens == 84
            links = list(
                await db.scalars(
                    select(RoomAssignmentRun.run_id).where(RoomAssignmentRun.room_id == fx.room_id)
                )
            )
            assert set(links) == {first_run, second_run}
            assert len(links) == 2
        await workers.start_api()
        strict = await _strict_quote(fx)
        cutoff = await verify_cutoff(fx, workers)
        await set_policy(fx, ROOM_MAX_ASSIGNMENTS, "4")
        await set_policy(fx, ROOM_MAX_RUNS, "4")
        turns = await verify_turns(fx)
        return {
            "over_capacity_fanout_roots": 0,
            "targets_sharing_root": len(ids),
            "concurrent_deliveries_at_cap_one": 1,
            "physical_runs_on_exhausted_root": 1,
            "fresh_human_root_runs": 1,
            "elapsed_request_new_inputs": 0,
            "request_priced_usd": str(paid),
            "room_priced_usd_from_distinct_requests": str(all_spend.priced_usd),
            "rejected_at_request_and_room_spend_caps": True,
            "strict_spend": strict,
            "after_claim_deadline": cutoff,
            "original_message_turns": turns,
        }
    finally:
        await workers.stop()
        await workers.start_api()
