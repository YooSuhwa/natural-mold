"""A committed room claim may exhaust its original request's budget before pickup."""

from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Literal
from unittest.mock import AsyncMock

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.authz.room_execution_scope import room_context_for_run
from app.models.room_work import RoomAssignment
from app.models.room_work_execution import RoomAssignmentRun
from app.models.token_usage import TokenUsage
from app.services import conversation_run_queue_launch as launch
from app.services import conversation_run_queue_worker as worker
from tests.authz.queue_resource_fixture import queue_resource_sql
from tests.rooms.room_execution_fixture import seed_unit_room_execution


@pytest.mark.parametrize("site", ["api", "worker"])
@pytest.mark.parametrize("reason", ["elapsed", "request_spend"])
async def test_detached_room_claim_stops_at_budget_before_loading_input(
    db: AsyncSession,
    monkeypatch: pytest.MonkeyPatch,
    site: Literal["api", "worker"],
    reason: Literal["elapsed", "request_spend"],
) -> None:
    rows = await seed_unit_room_execution(db)
    rows.run.status = "queued"
    rows.request.run_count = 1
    rows.request.max_cost_usd = Decimal("1")
    await db.commit()
    context = await room_context_for_run(db, rows.run.id, input_id=rows.input.id)
    assert context.assignment_id == rows.assignment.id

    if reason == "elapsed":
        rows.request.deadline_at = datetime.now(UTC) - timedelta(seconds=1)
    else:
        # A charge for the same request can settle between acceptance and dispatch.
        db.add(
            TokenUsage(
                tenant_id=rows.actor.tenant_id,
                org_id=rows.actor.org_id,
                caller_user_id=rows.actor.user_id,
                room_id=rows.room.id,
                room_request_id=rows.request.id,
                model_name="scripted-router",
                prompt_tokens=1,
                completion_tokens=1,
                total_tokens=2,
                estimated_cost=Decimal("1"),
            )
        )
    await db.commit()

    prepare, start = AsyncMock(), AsyncMock()
    monkeypatch.setattr(worker, "resolve_agent_context", prepare)
    monkeypatch.setattr(worker, "start_conversation_run", start)
    with queue_resource_sql(db) as statements:
        for _ in range(2):
            if site == "worker":
                await launch.launch_claimed_input_here(rows.input.id, expected_run_id=rows.run.id)
            else:
                await launch.launch_claimed_input(rows.input.id)
    prepare.assert_not_awaited()
    start.assert_not_awaited()
    reads = [sql.lower() for sql in statements if sql.lstrip().lower().startswith("select")]
    assert reads and not any("conversation_run_inputs.input_payload" in sql for sql in reads)

    await db.refresh(rows.run)
    await db.refresh(rows.input)
    await db.refresh(rows.assignment)
    await db.refresh(rows.request)
    code = f"room_budget_{reason}"
    assert (rows.run.status, rows.run.error_code, rows.run.started_at) == ("failed", code, None)
    assert (rows.assignment.status, rows.assignment.wait_reason, rows.assignment.outcome) == (
        "waiting",
        "budget",
        code,
    )
    assert (rows.input.status, rows.input.run_id) == ("failed", rows.run.id)
    assert not await db.scalar(
        select(RoomAssignment.id).where(
            RoomAssignment.room_id == rows.room.id,
            RoomAssignment.agent_id == rows.agent.id,
            RoomAssignment.status == "running",
        )
    )
    linked = (
        await db.execute(
            select(RoomAssignmentRun.run_id, RoomAssignmentRun.input_id).where(
                RoomAssignmentRun.request_id == rows.request.id
            )
        )
    ).all()
    assert linked == [(rows.run.id, rows.input.id)]
    assert rows.request.run_count == 1
