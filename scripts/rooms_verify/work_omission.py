"""Prove an ordinary organization actor cannot launch a valid, queued Rooms run."""

from __future__ import annotations

import asyncio
import json
import os
import time
from pathlib import Path
from typing import Any
from uuid import UUID

from sqlalchemy import text
from work_fixtures import WorkFixture
from work_processes import WorkProcesses
from work_runtime_observer import observations_for

from app.conversation_runs.site import ROOM_RUN_JOB
from app.models.conversation_run import RUN_TERMINAL_STATUSES


async def terminal(fixture: WorkFixture, request_id: UUID) -> dict[str, Any]:
    """Wait for both the physical run and its actual queue job to settle."""
    query = text("""
        SELECT physical.run_id, physical.conversation_id, physical.assignment_id,
               physical.input_id, run.status, run.error_code, run.source, run.user_id,
               delivery.status AS delivery_status, queued.status AS input_status,
               jobs.state AS job_status, jobs.type AS job_type, jobs.attempts,
               jobs.actor_id, jobs.payload->>'input_id' AS job_input
        FROM room_assignment_runs physical
        JOIN conversation_runs run ON run.id=physical.run_id
        JOIN room_deliveries delivery ON delivery.input_id=physical.input_id
        JOIN conversation_run_inputs queued ON queued.id=physical.input_id
        JOIN jobs ON jobs.resource_id=physical.run_id::text
                 AND jobs.idempotency_key=physical.run_id::text
        WHERE physical.request_id=:request AND physical.room_id=:room
    """)
    latest = None
    deadline = time.monotonic() + 120
    while time.monotonic() < deadline:
        async with fixture.db() as db:
            latest = (
                (await db.execute(query, {"request": request_id, "room": fixture.room_id}))
                .mappings()
                .one_or_none()
            )
        if (
            latest
            and latest["status"] in RUN_TERMINAL_STATUSES
            and latest["job_status"] in {"succeeded", "failed", "canceled"}
        ):
            if not (
                latest["attempts"] >= 1
                and latest["job_type"] == ROOM_RUN_JOB
                and latest["actor_id"] == latest["user_id"] == fixture.requester_id
                and latest["job_input"] == str(latest["input_id"])
                and latest["source"] == "chat"
                and latest["delivery_status"] == "accepted"
            ):
                raise AssertionError("The worker job did not match the admitted request")
            return dict(latest)
        await asyncio.sleep(0.2)
    async with fixture.db() as db:
        progress = await db.execute(
            text("""
                SELECT a.status AS assignment, a.wait_reason, a.hold_reason,
                       d.status AS delivery, input.status AS input, run.status AS run,
                       run.error_code, jobs.state AS job, jobs.attempts, jobs.error_code AS job_error
                FROM room_assignments a
                LEFT JOIN room_deliveries d ON d.assignment_id=a.id
                LEFT JOIN conversation_run_inputs input ON input.id=d.input_id
                LEFT JOIN conversation_runs run ON run.id=input.run_id
                LEFT JOIN jobs ON jobs.resource_id=run.id::text
                WHERE a.request_id=:request
            """),
            {"request": request_id},
        )
        status = [dict(row) for row in progress.mappings()]
    raise AssertionError(
        f"The admitted request did not reach terminal run and job states: {status}"
    )


async def effects(fixture: WorkFixture, request_id: UUID, run: dict[str, Any]) -> dict[str, Any]:
    query = text("""
        SELECT
          (SELECT count(*) FROM checkpoints WHERE thread_id=:thread) AS checkpoints,
          (SELECT count(*) FROM checkpoint_writes WHERE thread_id=:thread) AS checkpoint_writes,
          (SELECT count(*) FROM conversation_run_tool_receipts WHERE run_id=:run) AS tool_receipts,
          (SELECT count(*) FROM message_events WHERE conversation_id=:conversation
             AND status='completed') AS completed_journals,
          (SELECT count(*) FROM room_messages post
             JOIN room_messages original ON original.room_id=post.room_id
                AND original.thread_id=post.thread_id
             JOIN room_requests root ON root.message_id=original.id
             WHERE root.id=:request AND post.id!=original.id) AS shared_replies,
          (SELECT count(*) FROM token_usages
             WHERE conversation_id=:conversation OR run_id=:run OR auxiliary_run_id=:run
                OR room_request_id=:request) AS usage_rows,
          (SELECT count(*) FROM token_usages WHERE run_id=:run
             AND room_id=:room AND room_request_id=:request AND room_assignment_id=:assignment
             AND caller_user_id=:requester AND run_source='CHAT'
             AND prompt_tokens=30 AND completion_tokens=12) AS matched_primary_usage
    """)
    async with fixture.db() as db:
        result = await db.execute(
            query,
            {
                "thread": str(run["conversation_id"]),
                "conversation": run["conversation_id"],
                "run": run["run_id"],
                "request": request_id,
                "room": fixture.room_id,
                "assignment": run["assignment_id"],
                "requester": fixture.requester_id,
            },
        )
        return dict(result.mappings().one())


async def verify(fixture: WorkFixture, workers: WorkProcesses) -> dict[str, Any]:
    directory = Path(os.environ["ROOMS_WORK_OBSERVATIONS"])
    await fixture.configure_script(fixture.agent_a, "E2E_TOKEN_USAGE_STREAM_ROOMS_OMISSION_CASE")
    flag = directory / "omission-room"
    with flag.open("x", encoding="ascii") as handle:
        handle.write(str(fixture.room_id))
    if observations_for(directory, "omission"):
        raise AssertionError("Omission observations must start empty")

    try:
        await workers.start(mutation=True)
        mutant_pid = workers.history[-1]["pid"]
        request = await fixture.admit(await fixture.approved(), [fixture.agent_a])
        denied = await terminal(fixture, request.id)
        await workers.stop()
        changes = [
            json.loads(line)
            for line in (directory / "omission-worker.jsonl")
            .read_text(encoding="ascii")
            .splitlines()
        ]
        if (
            [entry["event"] for entry in changes] != ["context_omitted", "resolver_denied"]
            or changes[1]["status"] != 404
            or changes[1]["code"] != "CONVERSATION_NOT_FOUND"
            or any(
                row["worker_pid"] != mutant_pid
                or any(
                    row[key] != str(denied[key])
                    for key in (
                        "conversation_id",
                        "assignment_id",
                        "input_id",
                        "run_id",
                    )
                )
                for row in changes
            )
        ):
            raise AssertionError("The observed worker did not reject the exact stripped context")
        if denied["status"] != "failed" or denied["input_status"] != "failed":
            raise AssertionError("Missing Rooms authority did not terminalize the input and run")
        absent = await effects(fixture, request.id, denied)
        if (
            observations_for(directory, "omission")
            or (directory / "omission-dispatches").exists()
            or any(absent.values())
        ):
            raise AssertionError(
                f"The denied request produced a model call or stored output: {absent}"
            )
    finally:
        flag.unlink(missing_ok=True)

    await workers.start()
    control_pid = workers.history[-1]["pid"]
    control = await fixture.admit(await fixture.approved(), [fixture.agent_a])
    accepted = await terminal(fixture, control.id)
    await workers.stop()
    records = observations_for(directory, "omission")
    present = await effects(fixture, control.id, accepted)
    if not (
        accepted["status"] == "completed"
        and control.id != request.id
        and accepted["conversation_id"] != denied["conversation_id"]
        and control_pid != mutant_pid
        and records
        and all(
            row["pid"] == control_pid and row["process"] == "app.jobs.worker" for row in records
        )
        and present["checkpoints"] > 0
        and present["matched_primary_usage"] == present["usage_rows"] == 1
    ):
        raise AssertionError(
            f"The unmodified worker did not complete the positive control: {present}"
        )
    return {
        "mutation_boundary": "queued worker resolve_agent_context received ordinary OrgContext",
        "denial": {
            "request_id": str(request.id),
            "run_id": str(denied["run_id"]),
            "worker_pid": mutant_pid,
            "job_type": denied["job_type"],
            "job_attempts": denied["attempts"],
            "input_status": denied["input_status"],
            "run_status": denied["status"],
            "run_error_code": denied["error_code"],
            "resolver_code": changes[1]["code"],
            "resolver_status": changes[1]["status"],
            "provider_method_entries": 0,
            "tool_method_entries": 0,
            **absent,
        },
        "unmodified_control": {
            "request_id": str(control.id),
            "run_id": str(accepted["run_id"]),
            "worker_pid": control_pid,
            "job_type": accepted["job_type"],
            "job_attempts": accepted["attempts"],
            "run_status": accepted["status"],
            "provider_method_entries": len(records),
            **present,
        },
    }
