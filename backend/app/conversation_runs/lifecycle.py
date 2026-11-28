"""A run's lifecycle as the rest of the app uses it: wait for one, or for its job, to end.

``wait_run`` reads the run row and nothing else. Whoever needs the run's output reads the
committed events afterwards through its own authorized read. A wake (``wake``) only
shortens the sleep between two reads.
"""

from __future__ import annotations

import asyncio
import uuid
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.authz.org_context import OrgContext
from app.conversation_runs import site
from app.database import tenant_session
from app.jobs import service, wake
from app.models.conversation_run import ConversationRun
from app.models.job import TERMINAL_STATES, Job

# Between two reads while wakes arrive from every process, and while they do not.
_HEARD_SECONDS = 5.0
_UNHEARD_SECONDS = 1.0
# How often a waiter checks that a worker is still there to take its queued job.
_TAKE_BACK_SECONDS = 5.0


@dataclass(frozen=True, slots=True)
class RunOutcome:
    run_id: uuid.UUID
    conversation_id: uuid.UUID
    status: str
    active: bool
    error_code: str | None

    @property
    def ended(self) -> bool:
        """Finished, failed, canceled, or paused for a decision: nothing is executing."""
        return not self.active


async def read_run(
    context: OrgContext, run_id: uuid.UUID, *, sessions: Callable[[], Any] | None = None
) -> RunOutcome | None:
    run = ConversationRun
    query = select(run.conversation_id, run.status, run.is_active, run.error_code).where(
        run.id == run_id,
        run.user_id == context.user_id,
        run.org_id == context.org_id,
        run.tenant_id == context.tenant_id,
    )
    session = tenant_session(context, maker=sessions) if sessions else tenant_session(context)
    async with session as db:
        row = (await db.execute(query)).one_or_none()
    if row is None:
        return None
    return RunOutcome(run_id, row[0], row[1], bool(row[2]), row[3])


async def wait_run(
    context: OrgContext,
    run_id: uuid.UUID,
    *,
    seconds: float,
    sessions: Callable[[], Any] | None = None,
) -> RunOutcome | None:
    """The run once it has ended, or as it stands after ``seconds``.

    ``None`` when the caller's scope has no such run. A run that is still active when the
    time is up is returned as it is: the caller reports it as running and reads later.
    """
    loop = asyncio.get_running_loop()
    deadline = loop.time() + seconds
    outcome = await read_run(context, run_id, sessions=sessions)
    if outcome is None or outcome.ended:
        return outcome
    with wake.Waiter(run_id) as waiter:
        while True:
            outcome = await read_run(context, run_id, sessions=sessions)
            if outcome is None or outcome.ended:
                return outcome
            remaining = deadline - loop.time()
            if remaining <= 0:
                return outcome
            await waiter.wait(min(remaining, wake.poll_seconds(_UNHEARD_SECONDS, _HEARD_SECONDS)))


async def wait_handed_job(
    db: AsyncSession,
    job: Job,
    *,
    platform: Callable[[], Any],
    seconds: float | None = None,
) -> Job | None:
    """A job handed to the run workers, once a worker has ended it.

    ``None``: no worker that takes its type is alive and nobody had claimed it, so it was
    taken back and the caller executes the work itself. After ``seconds`` (``None``: no
    limit) the job is returned as it stands.
    """
    loop = asyncio.get_running_loop()
    deadline = None if seconds is None else loop.time() + seconds
    while True:
        remaining = None if deadline is None else deadline - loop.time()
        pause = _TAKE_BACK_SECONDS if remaining is None else min(_TAKE_BACK_SECONDS, remaining)
        job = await service.wait_job(db, job, seconds=pause)
        if job.state in TERMINAL_STATES:
            return job
        if job.state == "queued" and not await site.run_worker_alive(platform, job.type):
            if await service.withdraw_queued(db, job):
                return None
            continue
        if deadline is not None and loop.time() >= deadline:
            return job
