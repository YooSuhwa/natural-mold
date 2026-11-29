"""Where an accepted chat run executes.

``chat_run_execution`` is the operator's one switch for every path that has been moved.
A run goes to a worker only while a worker that takes its job type is alive (chat runs
``conversation.run``, trigger firings ``trigger.run``, Agent API runs ``agent_api.run``);
otherwise it runs in the process that accepted it, as before. Once a run has a job it
stays with the workers while its type is served. Background tasks started by an agent
require a worker for their whole lifetime, including after the last worker goes away.
"""

from __future__ import annotations

import asyncio
import time
import uuid
from collections.abc import Callable, Collection, Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from datetime import timedelta
from typing import Any, Final

from sqlalchemy import and_, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import settings
from app.jobs import service
from app.models.conversation import INDEPENDENT_JOB_SOURCE
from app.models.conversation_run import ConversationRun
from app.models.independent_chat_job import IndependentChatJob
from app.models.job import TERMINAL_STATES, Job, JobWorker

RUN_JOB: Final = "conversation.run"
TRIGGER_JOB: Final = "trigger.run"
API_JOB: Final = "agent_api.run"
# What a run worker serves. Other workers never take these: agent runs have their own
# workers and concurrency budget.
RUN_JOBS: Final = (RUN_JOB, TRIGGER_JOB, API_JOB)
# A worker beats once per poll; this many misses and it is treated as gone.
_ALIVE: Final = timedelta(seconds=30)
_CACHE_SECONDS: Final = 5.0

_in_worker = False
_stopping = False
_seen: dict[str, tuple[float, bool]] = {}


_lease_loss: ContextVar[tuple[uuid.UUID, asyncio.Event] | None] = ContextVar(
    "chat_job_lease_loss", default=None
)


@contextmanager
def holding_job_lease(run_id: uuid.UUID, lost: asyncio.Event) -> Iterator[None]:
    token = _lease_loss.set((run_id, lost))
    try:
        yield
    finally:
        _lease_loss.reset(token)


def current_lease_loss(run_id: uuid.UUID) -> asyncio.Event | None:
    current = _lease_loss.get()
    return current[1] if current is not None and current[0] == run_id else None


def serving_runs() -> bool:
    """This process is a worker that takes agent run jobs."""
    return _in_worker


def serve_runs(value: bool = True) -> None:
    global _in_worker, _stopping, _seen
    _in_worker = value
    _stopping = False
    _seen = {}


def stop_serving() -> None:
    """The worker was told to stop: handlers that only watch a run give their job back."""
    global _stopping
    _stopping = True


def stopping() -> bool:
    return _stopping


def forget_workers() -> None:
    """Drop the cached answer (tests, and after the setting changed)."""
    global _seen
    _seen = {}


async def worker_alive(db: AsyncSession, job_type: str = RUN_JOB) -> bool:
    """A worker that takes ``job_type`` has reported recently (platform session)."""
    rows = await db.scalars(
        select(JobWorker.job_types).where(
            JobWorker.heartbeat_at >= service.queue_clock(db, offset=-_ALIVE)
        )
    )
    return any(job_type in types for types in rows)


async def run_worker_alive(platform: Callable[[], Any], job_type: str = RUN_JOB) -> bool:
    """Whether a worker for ``job_type`` is alive right now, whatever the setting says
    (cached briefly)."""
    seen = _seen.get(job_type)
    if seen is not None and time.monotonic() - seen[0] < _CACHE_SECONDS:
        return seen[1]
    async with platform() as db:
        alive = await worker_alive(db, job_type)
    _seen[job_type] = (time.monotonic(), alive)
    return alive


async def runs_on_worker(platform: Callable[[], Any], job_type: str = RUN_JOB) -> bool:
    """Whether a run accepted now is handed to a worker instead of started here."""
    if settings.chat_run_execution != "worker":
        return False
    return await run_worker_alive(platform, job_type)


async def requires_task_worker(db: AsyncSession, conversation_id: uuid.UUID, source: str) -> bool:
    """Only a run worker executes a task the parent agent started, including its resumes."""
    if source != INDEPENDENT_JOB_SOURCE:
        return False
    return bool(
        await db.scalar(
            select(
                select(IndependentChatJob.id)
                .where(
                    IndependentChatJob.child_conversation_id == conversation_id,
                    IndependentChatJob.origin == "agent",
                )
                .exists()
            )
        )
    )


async def runs_held_by_workers(
    db: AsyncSession, run_ids: Collection[uuid.UUID], platform: Callable[[], Any]
) -> set[uuid.UUID]:
    """The runs the workers are responsible for right now.

    A run with an unfinished job is theirs while a worker holds the job's lease or a worker
    for its job type is alive to take it. A job nobody can take (the last such worker is
    gone) holds nothing: the run goes back to the process that accepted it, or to the
    stale sweep. A chat run's job is keyed by the run; a blocking Agent API run's job
    names the run as its resource. An agent-started background task waits for a worker
    even when the last worker is gone.
    """
    if not run_ids:
        return set()
    keys = [str(run_id) for run_id in run_ids]
    rows = (
        await db.execute(
            select(
                Job.type,
                Job.idempotency_key,
                Job.resource_id,
                and_(Job.state == "running", Job.lease_until > service.queue_clock(db)),
            ).where(
                Job.state.notin_(TERMINAL_STATES),
                or_(
                    and_(Job.type == RUN_JOB, Job.idempotency_key.in_(keys)),
                    and_(Job.type == API_JOB, Job.resource_id.in_(keys)),
                ),
            )
        )
    ).all()
    if not rows:
        return set()
    held: set[uuid.UUID] = set()
    without_worker: list[uuid.UUID] = []
    for job_type, key, resource, leased in rows:
        run_key = key if job_type == RUN_JOB else resource
        if run_key and (leased or await run_worker_alive(platform, job_type)):
            held.add(uuid.UUID(run_key))
        elif run_key and job_type == RUN_JOB:
            without_worker.append(uuid.UUID(run_key))
    if without_worker:
        # User-started work can fall back to the API. Agent-started task conversations
        # keep their worker ownership across an outage, including follow-ups and resumes.
        held.update(
            await db.scalars(
                select(ConversationRun.id)
                .join(
                    IndependentChatJob,
                    IndependentChatJob.child_conversation_id == ConversationRun.conversation_id,
                )
                .where(ConversationRun.id.in_(without_worker), IndependentChatJob.origin == "agent")
            )
        )
    return held
