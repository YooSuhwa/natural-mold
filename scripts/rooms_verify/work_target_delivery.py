"""Kill the sender after its first committed target and recover both through real worker jobs."""

# ruff: noqa: S101 -- these assertions define the acceptance gate.

from __future__ import annotations

import asyncio
import os
import signal
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING
from urllib.parse import urlparse
from uuid import UUID

from fastapi import FastAPI
from sqlalchemy import select

from app.authz.org_context import OrgContext
from app.authz.runtime import authz_runtime
from app.conversation_runs.site import ROOM_RUN_JOB
from app.database import tenant_session
from app.exceptions import AppError
from app.models.conversation_run import ConversationRun
from app.models.job import Job
from app.models.room_work import RoomAssignment, RoomRequest, RoomTask
from app.models.room_work_execution import RoomAssignmentRun, RoomDelivery
from app.services.room_work import dispatch_room_assignment

if TYPE_CHECKING:
    from work_fixtures import WorkFixture
    from work_processes import WorkProcesses

SCRIPT = Path(__file__).resolve()
READY = b"ROOMS_FIRST_TARGET_COMMITTED\n"


@dataclass(frozen=True)
class Attempt:
    id: UUID
    task: UUID
    agent: UUID
    no: int
    current: bool
    status: str
    outcome: str | None
    delivery: UUID
    input: UUID | None
    conversation: UUID | None
    run: UUID | None
    run_status: str | None
    observed_status: str | None


async def attempts(fx: WorkFixture, root: UUID) -> list[Attempt]:
    assignment, delivery, link, run = (
        RoomAssignment,
        RoomDelivery,
        RoomAssignmentRun,
        ConversationRun,
    )
    query = (
        select(
            assignment.id,
            assignment.task_id,
            assignment.agent_id,
            assignment.attempt_no,
            assignment.is_current,
            assignment.status,
            assignment.outcome,
            delivery.id,
            delivery.input_id,
            delivery.conversation_id,
            run.id,
            run.status,
            link.observed_status,
        )
        .select_from(assignment)
        .join(delivery, delivery.assignment_id == assignment.id)
        .outerjoin(link, link.assignment_id == assignment.id)
        .outerjoin(run, run.id == link.run_id)
        .where(assignment.request_id == root)
        .order_by(assignment.task_id, assignment.attempt_no)
    )
    async with fx.db() as db:
        rows = (await db.execute(query)).all()
        count = list(await db.scalars(select(assignment.id).where(assignment.request_id == root)))
    assert sorted(count) == sorted(row.id for row in rows), "An attempt lost or duplicated work"
    return [Attempt(*row) for row in rows]


async def completed(fx: WorkFixture, root: UUID, *, currents: set[UUID]) -> list[Attempt]:
    async with asyncio.timeout(120):
        while True:
            rows = await attempts(fx, root)
            current = [row for row in rows if row.current]
            assert {row.id for row in current} == currents
            bad = [
                (row.no, row.status, row.run_status)
                for row in current
                if row.status in {"failed", "rejected", "canceled"}
                or row.run_status in {"failed", "canceled", "stale"}
            ]
            assert not bad, f"Real worker failed to complete target(s): {bad}"
            if all(
                row.status == row.run_status == row.observed_status == "completed"
                for row in current
            ):
                expected = {str(row.run) for row in current}
                async with fx.db() as db:
                    jobs = (
                        await db.execute(
                            select(Job.resource_id, Job.state, Job.attempts).where(
                                Job.resource_id.in_(expected),
                                Job.type == ROOM_RUN_JOB,
                                Job.actor_id == fx.requester_id,
                            )
                        )
                    ).all()
                assert sorted(row.resource_id for row in jobs) == sorted(expected), (
                    "A completed room run did not travel through its own worker job"
                )
                assert all(row.attempts == 1 for row in jobs)
                assert not any(row.state in {"failed", "canceled"} for row in jobs)
                if all(row.state == "succeeded" for row in jobs):
                    return current
            await asyncio.sleep(0.25)


async def first_delivery(tenant: UUID, org: UUID, actor: UUID, assignment: UUID) -> None:
    dsn = urlparse(os.environ["DATABASE_URL"])
    if (
        dsn.hostname not in {"localhost", "127.0.0.1", "::1"}
        or not dsn.path.startswith("/moldy_e2e_scripted_agui_")
        or os.environ["DB_RLS_ENABLED"].lower() != "true"
        or os.environ["AUTHZ_MODE"] != "enforce"
    ):
        raise ValueError("First delivery requires the isolated Rooms acceptance database")
    async with (
        authz_runtime(FastAPI()) as authz,
        tenant_session(OrgContext(org_id=org, tenant_id=tenant, user_id=actor)) as db,
    ):
        delivered = await dispatch_room_assignment(db, assignment, authz=authz)
        assert delivered.input_id is not None
        await db.commit()
    sys.stdout.buffer.write(READY)
    sys.stdout.buffer.flush()
    await asyncio.Event().wait()  # The parent terminates this specific process at this boundary.


async def kill_after_first_commit(
    fx: WorkFixture, assignment: UUID, workers: WorkProcesses
) -> None:
    process = await asyncio.create_subprocess_exec(
        sys.executable,
        str(SCRIPT),
        *map(str, [fx.tenant_id, fx.org_id, fx.requester_id, assignment]),
        stdout=asyncio.subprocess.PIPE,
        env=workers.env,
    )
    try:
        assert process.stdout is not None
        async with asyncio.timeout(45):
            while (line := await process.stdout.readline()) != READY:
                assert line, "First target process exited before its delivery commit"
        process.kill()
        assert await process.wait() == -signal.SIGKILL
    finally:
        if process.returncode is None:
            process.kill()
            await process.wait()


async def distinct_targets(
    fx: WorkFixture, workers: WorkProcesses
) -> tuple[UUID, Attempt, Attempt]:
    targets = [fx.agent_a, fx.agent_c]
    message = await fx.approved(agent_ids=targets)
    await workers.stop_api()
    try:
        root = (await fx.admit(message, targets)).id
        before = await attempts(fx, root)
        assert len(before) == 2
        assert len({r.task for r in before}) == 2
        assert {r.agent for r in before} == set(targets)
        assert all(r.input is None and r.run is None and r.current and r.no == 1 for r in before)
        writer, research = (next(r for r in before if r.agent == target) for target in targets)
        await kill_after_first_commit(fx, research.id, workers)
        half = await attempts(fx, root)
        assert {r.id for r in half if r.input} == {research.id}
        [first_input] = [r.input for r in half if r.input]
        try:
            await fx.admit(message, [fx.agent_a, fx.agent_b])
        except AppError as error:
            if (error.status, error.code) != (409, "ROOM_WORK_TARGETS_CHANGED"):
                raise
        else:
            raise AssertionError("A retried message changed its frozen targets")
        assert (await fx.admit(message, list(reversed(targets)))).id == root
        assert await attempts(fx, root) == half, "Retry dispatched or replaced a frozen target"
        async with fx.db() as db:
            assert list(
                await db.scalars(select(RoomRequest.id).where(RoomRequest.message_id == message))
            ) == [root]
            assert set(
                await db.scalars(select(RoomTask.id).where(RoomTask.request_id == root))
            ) == {writer.task, research.task}
        await workers.start()
    finally:
        await workers.start_api()
    by_agent = {r.agent: r for r in await completed(fx, root, currents={writer.id, research.id})}
    writer, research = (by_agent[target] for target in targets)
    assert research.input == first_input
    assert writer.run
    assert research.run
    assert writer.run != research.run
    assert writer.input
    assert research.input
    assert writer.input != research.input
    assert writer.conversation
    assert research.conversation
    assert writer.conversation != research.conversation
    await workers.stop()
    return root, writer, research


if __name__ == "__main__":
    asyncio.run(first_delivery(*(UUID(value) for value in sys.argv[1:])))
