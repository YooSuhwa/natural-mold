"""S16 on PostgreSQL, OpenFGA, the scheduler process and the chat worker process."""

# ruff: noqa: S101 -- these assertions define the acceptance gate.

from __future__ import annotations

import asyncio
import json
import os
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import TYPE_CHECKING
from uuid import UUID, uuid4

from sqlalchemy import select
from work_target_delivery import Attempt, attempts, completed, distinct_targets

from app.authz.room_execution_scope import room_context_for_run
from app.exceptions import AppError
from app.models.conversation_run import ConversationRun
from app.models.room_work import RoomRequest
from app.models.room_work_command import RoomWorkCommand
from app.models.room_work_execution import RoomAssignmentRun
from app.services.room_assignment_run_state import observe_room_run

if TYPE_CHECKING:
    from work_fixtures import WorkFixture
    from work_processes import WorkProcesses


async def successor(fx: WorkFixture, root: UUID, command_id: UUID, previous: Attempt) -> Attempt:
    # Wait for the API leader to advance the committed stop receipt in its own transaction.
    async with asyncio.timeout(60):
        while True:
            async with fx.db() as db:
                status, result = (
                    await db.execute(
                        select(RoomWorkCommand.status, RoomWorkCommand.result_assignment_id).where(
                            RoomWorkCommand.id == command_id
                        )
                    )
                ).one()
            if status == "applied":
                [current] = [
                    row
                    for row in await attempts(fx, root)
                    if row.task == previous.task and row.current
                ]
                assert current.no == previous.no + 1
                assert current.id != previous.id
                assert current.id == result
                return current
            assert status in {"stopping", "ready"}, f"Assignment rotation stopped at {status}"
            await asyncio.sleep(0.25)


@contextmanager
def hold_next_job() -> Iterator[Path]:
    # An observed, isolated worker holds its first claimed job until the flag is removed.
    directory = Path(os.environ["ROOMS_WORK_OBSERVATIONS"])
    armed = directory / "hold-next-claimed-job"
    with armed.open("x"):
        pass
    try:
        yield directory / "runtime.jsonl"
    finally:
        armed.unlink(missing_ok=True)


async def wait_for_claim(trace: Path, input_id: UUID, workers: WorkProcesses) -> UUID:
    def claims() -> list[dict]:
        try:
            return [json.loads(line) for line in trace.read_text().splitlines()]
        except FileNotFoundError:
            return []

    async with asyncio.timeout(35):
        while True:
            for event in await asyncio.to_thread(claims):
                if event.get("case") == "held_claim" and event["input_id"] == str(input_id):
                    assert event["process"] == "app.jobs.worker"
                    assert event["pid"] in {
                        p["pid"] for p in workers.history if p["role"] == "worker"
                    }
                    return UUID(event["run_id"])
            await asyncio.sleep(0.1)


async def run(fx: WorkFixture, workers: WorkProcesses) -> tuple[list[Attempt], dict]:
    from work_proposals import command, verify_proposal_denials, verify_stale_proposal

    root, original, research = await distinct_targets(fx, workers)
    denials = await verify_proposal_denials(fx, original.task, original.id, fx.agent_b)
    baseline = await attempts(fx, root)
    propose_key, confirm_key = uuid4(), uuid4()
    proposal = await command(
        fx,
        "manager",
        original.task,
        original.id,
        "reassign",
        target_agent_id=fx.agent_b,
        client_request_id=propose_key,
    )
    assert proposal.status == "proposed"
    assert proposal.proposal_id == proposal.id
    alternate = await command(
        fx, "manager", original.task, original.id, "reassign", target_agent_id=fx.agent_c
    )
    assert alternate.status == "proposed"
    assert alternate.id != proposal.id
    assert await attempts(fx, root) == baseline
    await workers.start()
    with hold_next_job() as trace:
        confirmed = await command(
            fx,
            "requester",
            original.task,
            original.id,
            "confirm_proposal",
            proposal_id=proposal.id,
            client_request_id=confirm_key,
        )
        assert confirmed.status == "stopping"
        assert confirmed.assignment_id == original.id
        assert (
            await command(
                fx,
                "requester",
                original.task,
                original.id,
                "confirm_proposal",
                proposal_id=proposal.id,
                client_request_id=confirm_key,
            )
            == confirmed
        )
        replacement = await successor(fx, root, confirmed.id, original)
        current = await attempts(fx, root)
        assert [r for r in current if r.task == research.task] == [research]
        assert replacement.agent == fx.agent_b
        assert replacement.no == 2
        assert replacement.status != "completed"
        assert replacement.input is not None
        held_run = await wait_for_claim(trace, replacement.input, workers)
        # Deliver an actual terminal notification again after its bound attempt was superseded.
        assert original.run is not None
        async with fx.db() as db:
            old_run = await db.get(ConversationRun, original.run)
            assert old_run is not None
            assert old_run.status == "completed"
            await observe_room_run(db, old_run, previous_status="running")
        try:
            async with fx.db() as db:
                await room_context_for_run(db, original.run)
        except AppError as error:
            if error.status != 404:
                raise
        else:
            raise AssertionError(
                "A superseded physical run obtained fresh room execution authority"
            )
        # Only the worker can complete B; the API may already have queued its physical run.
        current = await attempts(fx, root)
        assert [r for r in current if r.task == research.task] == [research]
        [unchanged] = [r for r in current if r.task == original.task and r.current]
        assert unchanged.run == held_run
        assert unchanged.id == replacement.id
        assert unchanged.status != "completed"
    await completed(fx, root, currents={research.id, replacement.id})
    stale = await verify_stale_proposal(
        fx, original.task, original.id, alternate.id, replacement.id
    )
    reassigned = await command(
        fx,
        "requester",
        original.task,
        replacement.id,
        "reassign",
        target_agent_id=fx.agent_a,
    )
    assert reassigned.status == "stopping"
    assert reassigned.assignment_id == replacement.id
    last = await successor(fx, root, reassigned.id, replacement)
    await completed(fx, root, currents={research.id, last.id})
    await workers.stop()
    final = await attempts(fx, root)
    assert [r for r in final if r.task == research.task] == [research]
    history = [r for r in final if r.task == original.task]
    assert [r.no for r in history] == [1, 2, 3]
    assert [r.agent for r in history] == [fx.agent_a, fx.agent_b, fx.agent_a]
    assert [r.current for r in history] == [False, False, True]
    assert all(r.observed_status == "completed" for r in final)
    assert all(r.conversation and r.run and r.input for r in final)
    assert len({r.conversation for r in final}) == len({r.run for r in final}) == len(final) == 4
    assert len({r.input for r in final}) == len({r.delivery for r in final}) == 4
    async with fx.db() as db:
        budget = await db.get_one(RoomRequest, root)
        turns = list(
            await db.scalars(
                select(RoomAssignmentRun.turn_kind)
                .where(RoomAssignmentRun.request_id == root)
                .order_by(RoomAssignmentRun.request_run_number)
            )
        )
        assert budget.run_count == len(final)
        assert budget.auto_run_streak == 2
        assert turns == ["requester", "continuation", "automatic", "automatic"]
    return final, {
        "shared_run_count": len(turns),
        "shared_turn_history": turns,
        "root_requests": 1,
        "target_tasks": 2,
        "retry_with_different_targets": "ROOM_WORK_TARGETS_CHANGED",
        "initial_inputs_committed_before_SIGKILL": 1,
        "initial_inputs_after_scheduler_restart": 2,
        "writer_assignees": ["A", "B", "A"],
        "writer_attempts": 3,
        "writer_distinct_conversations": 3,
        "research_unchanged_after_writer_reassignment": True,
        "late_completed_run_notification_applied_to_replacement": False,
        "superseded_run_regained_execute_authority": False,
        "current_completed_attempts": 2,
        "physical_worker_runs": 4,
        "observed_terminal_runs": 4,
        "succeeded_worker_jobs_single_claim": 4,
        "manager_proposal_denials": denials,
        "competing_manager_proposal": stale,
        "requester_confirmation_replay_created_attempts": 0,
    }


def observed_runs(directory: Path, workers: WorkProcesses, attempts: list[Attempt]) -> int:
    worker_pids = {row["pid"] for row in workers.history if row["role"] == "worker"}
    expected = {(str(row.run), str(row.input)) for row in attempts}
    events = [
        event
        for line in (directory / "runtime.jsonl").read_text().splitlines()
        if (event := json.loads(line)).get("case") == "job_start"
        and (event["run_id"], event["input_id"]) in expected
    ]
    assert {(event["run_id"], event["input_id"]) for event in events} == expected
    assert len(events) == len(attempts)
    assert all(
        event["pid"] in worker_pids and event["process"] == "app.jobs.worker" for event in events
    )
    return len(events)


async def verify(fixture: WorkFixture, workers: WorkProcesses) -> dict:
    directory = Path(os.environ["ROOMS_WORK_OBSERVATIONS"])
    marker = directory / "record-job-starts"
    await asyncio.to_thread(marker.touch, exist_ok=False)
    try:
        rows, evidence = await run(fixture, workers)
        evidence["observed_worker_process_job_starts"] = await asyncio.to_thread(
            observed_runs, directory, workers, rows
        )
        return evidence
    finally:
        await asyncio.to_thread(marker.unlink, missing_ok=True)
