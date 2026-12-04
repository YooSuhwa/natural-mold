"""Expire a request between the native queue claim and its worker's first model call."""

# ruff: noqa: S101 -- assertions define the acceptance criteria.

from __future__ import annotations

import os
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import TYPE_CHECKING

from sqlalchemy import select
from work_omission import effects, terminal
from work_runtime_observer import observations_for
from work_targets import hold_next_job, wait_for_claim

from app.models.conversation_run_input import ConversationRunInput
from app.models.room_work import RoomAssignment, RoomRequest
from app.models.room_work_execution import RoomDelivery

if TYPE_CHECKING:
    from work_fixtures import WorkFixture
    from work_processes import WorkProcesses


async def verify_cutoff(fx: WorkFixture, workers: WorkProcesses) -> dict:
    room = await fx.sibling_room()
    targets = [room.agent_a]
    marker = "E2E_TOKEN_USAGE_STREAM_ROOMS_BUDGET_QUOTE"
    await room.configure_script(room.agent_a, marker)
    directory = Path(os.environ["ROOMS_WORK_OBSERVATIONS"])
    before = len(observations_for(directory, "budget_quote"))
    control = await room.admit(await room.approved(agent_ids=targets), targets)
    completed = await terminal(room, control.id)
    assert completed["status"] == "completed"
    assert completed["attempts"] == 1
    assert (await effects(room, control.id, completed))["matched_primary_usage"] == 1
    control_calls = observations_for(directory, "budget_quote")[before:]
    assert [event["process"] for event in control_calls if event["method"] == "_generate"] == [
        "app.jobs.worker"
    ]

    message_id = await room.approved(agent_ids=targets)
    with hold_next_job() as trace:
        request = await room.admit(message_id, targets)
        async with room.db() as db:
            input_id = (
                await db.scalars(
                    select(RoomDelivery.input_id).where(RoomDelivery.request_id == request.id)
                )
            ).one()
            assert input_id is not None
        run_id = await wait_for_claim(trace, input_id, workers)
        async with room.db() as db:
            queued = await db.get_one(ConversationRunInput, input_id)
            assert (queued.status, queued.run_id) == ("claimed", run_id)
            request_row = await db.get_one(RoomRequest, request.id)
            now = datetime.now(UTC)
            assert request_row.deadline_at is not None
            assert request_row.deadline_at > now
            request_row.deadline_at = now - timedelta(seconds=1)

    stopped = await terminal(room, request.id)
    assert (stopped["run_id"], stopped["input_id"]) == (run_id, input_id)
    assert (stopped["status"], stopped["error_code"]) == ("failed", "room_budget_elapsed")
    assert stopped["attempts"] == 1
    async with room.db() as db:
        assignment = await db.get_one(RoomAssignment, stopped["assignment_id"])
        assert (assignment.status, assignment.wait_reason, assignment.outcome) == (
            "waiting",
            "budget",
            "room_budget_elapsed",
        )
        input_row = await db.get_one(ConversationRunInput, input_id)
        assert (input_row.status, input_row.run_id) == ("failed", run_id)

    observed = await effects(room, request.id, stopped)
    assert observed["usage_rows"] == 0
    assert observed["tool_receipts"] == 0
    assert observed["shared_replies"] == 0
    assert len(observations_for(directory, "budget_quote")) == before + len(control_calls)
    return {
        "claim_verified_before_deadline_changed": True,
        "physical_run_error": stopped["error_code"],
        "input_kept_physical_run": True,
        "assignment_wait": assignment.wait_reason,
        "positive_control_worker_generations": 1,
        "expired_provider_entries": 0,
        "expired_usage_rows": observed["usage_rows"],
        "queue_claim_attempts": stopped["attempts"],
    }
