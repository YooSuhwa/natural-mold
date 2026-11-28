"""Where an accepted chat run executes.

``chat_run_execution`` is the operator's one switch for every path that has been moved.
A run goes to a worker only while a worker that takes ``conversation.run`` jobs is alive;
otherwise it runs in the process that accepted it, as before. Once a run has a job it
stays with the workers: the job, not the setting, says who owns it.
"""

from __future__ import annotations

import time
import uuid
from collections.abc import Callable, Collection
from datetime import timedelta
from typing import Any, Final

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import settings
from app.jobs import service
from app.models.job import TERMINAL_STATES, Job

RUN_JOB: Final = "conversation.run"
# A worker beats once per poll; this many misses and it is treated as gone.
_ALIVE: Final = timedelta(seconds=30)
_CACHE_SECONDS: Final = 5.0

_in_worker = False
_seen: tuple[float, bool] | None = None


def serving_runs() -> bool:
    """This process is a worker that takes ``conversation.run`` jobs."""
    return _in_worker


def serve_runs(value: bool = True) -> None:
    global _in_worker, _seen
    _in_worker = value
    _seen = None


def forget_workers() -> None:
    """Drop the cached answer (tests, and after the setting changed)."""
    global _seen
    _seen = None


async def worker_alive(db: AsyncSession) -> bool:
    """A worker for chat runs has reported recently (platform session)."""
    moment = service.now()
    return any(
        RUN_JOB in (row.job_types or []) and service.heartbeat_age(row, at=moment) <= _ALIVE
        for row in await service.workers(db)
    )


async def runs_on_worker(platform: Callable[[], Any]) -> bool:
    """Whether a run accepted now is handed to a worker instead of started here."""
    global _seen
    if _in_worker:
        # A worker keeps its conversations: what follows a run it executed is its job too.
        return True
    if settings.chat_run_execution != "worker":
        return False
    if _seen is not None and time.monotonic() - _seen[0] < _CACHE_SECONDS:
        return _seen[1]
    async with platform() as db:
        alive = await worker_alive(db)
    _seen = (time.monotonic(), alive)
    return alive


async def runs_with_jobs(db: AsyncSession, run_ids: Collection[uuid.UUID]) -> set[uuid.UUID]:
    """The runs a worker is responsible for: those with an unfinished job."""
    if not run_ids:
        return set()
    keys = await db.scalars(
        select(Job.idempotency_key).where(
            Job.type == RUN_JOB,
            Job.idempotency_key.in_([str(run_id) for run_id in run_ids]),
            Job.state.notin_(TERMINAL_STATES),
        )
    )
    return {uuid.UUID(key) for key in keys if key}
