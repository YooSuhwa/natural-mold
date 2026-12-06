"""Where an accepted chat run executes.

``chat_run_execution`` is the operator's one switch for every path that has been moved.
A run goes to a worker only while a worker that takes its job type is alive (chat runs
``conversation.run``, trigger firings ``trigger.run``, Agent API runs ``agent_api.run``);
otherwise it runs in the process that accepted it. Agent-started background tasks and
versioned protected chat jobs keep their worker assignment when the last
compatible worker goes away.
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
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import settings
from app.jobs import service
from app.models.conversation import INDEPENDENT_JOB_SOURCE
from app.models.conversation_run import ConversationRun
from app.models.independent_chat_job import IndependentChatJob
from app.models.job import TERMINAL_STATES, Job, JobWorker

RUN_JOB: Final = "conversation.run"
LEGACY_GATED_RUN_JOB: Final = "conversation.run@v2"
GATED_RUN_JOB: Final = "conversation.run@v3"
# Earlier chat workers have no Room assignment checks or runtime isolation.
ROOM_RUN_JOB: Final = "conversation.room.run@v1"
LEGACY_GATED_ROOM_RUN_JOB: Final = "conversation.room.run@v2"
GATED_ROOM_RUN_JOB: Final = "conversation.room.run@v3"
ROOM_TEXT_RUN_JOB: Final = "conversation.room.run@v4"
LEGACY_ROOM_TEXT_CONTROL_JOB: Final = "conversation.room.run@v5"
ROOM_TEXT_CONTROL_JOB: Final = "conversation.room.run@v6"
ROOM_JOBS: Final = (
    ROOM_RUN_JOB,
    LEGACY_GATED_ROOM_RUN_JOB,
    GATED_ROOM_RUN_JOB,
    ROOM_TEXT_RUN_JOB,
    LEGACY_ROOM_TEXT_CONTROL_JOB,
    ROOM_TEXT_CONTROL_JOB,
)
CHAT_JOBS: Final = (RUN_JOB, LEGACY_GATED_RUN_JOB, GATED_RUN_JOB, *ROOM_JOBS)
TRIGGER_JOB: Final = "trigger.run"
API_JOB: Final = "agent_api.run"
# What a run worker serves. Other workers never take these: agent runs have their own
# workers and concurrency budget.
RUN_JOBS: Final = (*CHAT_JOBS, TRIGGER_JOB, API_JOB)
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
    return any(job_type in types for types in await _live_worker_types(db))


async def _live_worker_types(db: AsyncSession) -> list[list[str]]:
    rows = await db.scalars(
        select(JobWorker.job_types).where(
            JobWorker.heartbeat_at >= service.queue_clock(db, offset=-_ALIVE)
        )
    )
    return list(rows)


async def require_gate_capable_workers(platform: Callable[[], Any]) -> None:
    """Check the fleet anew before enabling or admitting a protected web turn."""
    from app.conversation_gate.decisions import GateReason, GateRejected

    try:
        async with platform() as db:
            fleet = await _live_worker_types(db)
    except SQLAlchemyError:
        raise GateRejected(GateReason.WORKER_INCOMPATIBLE) from None
    if any(
        GATED_RUN_JOB not in types and (RUN_JOB in types or LEGACY_GATED_RUN_JOB in types)
        for types in fleet
    ):
        raise GateRejected(GateReason.WORKER_INCOMPATIBLE)


async def require_room_text_capable_workers(platform: Callable[[], Any]) -> None:
    """A Room text command needs workers that can reconstruct its authenticated surface."""
    await _require_room_workers(platform, ROOM_TEXT_RUN_JOB)


async def require_room_control_capable_workers(platform: Callable[[], Any]) -> None:
    """New product Rooms require workers that understand their durable controls."""
    await _require_room_workers(platform, ROOM_TEXT_CONTROL_JOB)


async def _require_room_workers(platform: Callable[[], Any], required: str) -> None:
    from app.conversation_gate.decisions import GateReason, GateRejected

    try:
        async with platform() as db:
            fleet = await _live_worker_types(db)
    except SQLAlchemyError:
        raise GateRejected(GateReason.WORKER_INCOMPATIBLE) from None
    if any(required not in types and not set(CHAT_JOBS).isdisjoint(types) for types in fleet):
        raise GateRejected(GateReason.WORKER_INCOMPATIBLE)


async def run_worker_alive(platform: Callable[[], Any], job_type: str = RUN_JOB) -> bool:
    """Whether a worker for ``job_type`` is alive right now, whatever the setting says
    (cached briefly)."""
    seen = _seen.get(job_type)
    if seen is not None and time.monotonic() - seen[0] < _CACHE_SECONDS:
        return seen[1]
    async with platform() as db:
        fleet = await _live_worker_types(db)
    checked = time.monotonic()
    for name in CHAT_JOBS if job_type in CHAT_JOBS else (job_type,):
        _seen[name] = (checked, any(name in types for types in fleet))
    return _seen[job_type][1]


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
    gone) usually returns its run to the accepting process or the stale sweep. Protected
    chat jobs and agent-started background tasks wait for a compatible worker even during
    an outage. Chat jobs are keyed by run ID. A blocking Agent API job names its run as
    its resource.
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
                    and_(Job.type.in_(CHAT_JOBS), Job.idempotency_key.in_(keys)),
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
        run_key = key if job_type in CHAT_JOBS else resource
        if run_key and (
            job_type in (LEGACY_GATED_RUN_JOB, GATED_RUN_JOB, *ROOM_JOBS)
            or leased
            or await run_worker_alive(platform, job_type)
        ):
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
