"""How many of one conversation's background tasks work at the same time.

A task is accepted at once and keeps its run and its ``conversation.run`` job from then
on. What waits is the job: it is stored with a start time no worker ever reaches
(``PARKED_UNTIL``), and ``release`` moves the oldest waiting jobs to "now" while fewer than
the limit work. Nothing else is recorded: a turn is taken by a job a worker may claim and
given up when the run stops being active, however it ended (finished, failed, cancelled,
stale, or stopped for the user's approval). The run started by the user's decision is
accepted like any other and waits its turn in the same line, ahead of work that has not
begun.

``release`` runs where a turn can become free or wanted: when a task's run is handed to
the workers, right after a task's run ends, and in the API's queue recovery, which also
closes the job of a run that was cancelled while it waited.
"""

from __future__ import annotations

import logging
import uuid
from collections import defaultdict
from datetime import UTC, datetime
from typing import Final

from sqlalchemy import (
    ColumnElement,
    DateTime,
    String,
    and_,
    case,
    cast,
    func,
    literal,
    select,
    update,
)
from sqlalchemy.ext.asyncio import AsyncSession

from app.authz.execution_lock_cursor import LockClass
from app.authz.org_context import OrgContext
from app.authz.organization_execution_gateway import lock_query
from app.authz.organization_execution_locks import lock_run_capacity_last
from app.authz.scoping import private_scope_predicate
from app.conversation_runs.site import RUN_JOB
from app.database import async_session, is_postgres, platform_session, tenant_session
from app.feature_settings import ASYNC_MAX_CONCURRENT, effective_limit
from app.jobs import service, wake
from app.models.conversation_run import ConversationRun
from app.models.independent_chat_job import IndependentChatJob
from app.models.job import Job
from app.services.conversation_run_state import request_cancel_run
from app.services.independent_job_runs import TaskRun, agent_task_runs

logger = logging.getLogger(__name__)
# Later than any clock a worker claims with, and well inside every database's range.
PARKED_UNTIL: Final = datetime(9999, 1, 1, tzinfo=UTC)
_SCAN: Final = 256


def start_time(db: AsyncSession, run_id: uuid.UUID) -> ColumnElement[datetime]:
    """When the job of ``run_id`` may be claimed: now, unless it is a task's run.

    Decided inside the statement that stores the job, so an ordinary run costs nothing
    more and a task's run is never claimable before ``release`` has counted it.
    """
    task_run = (
        select(IndependentChatJob.id)
        .join(
            ConversationRun,
            ConversationRun.conversation_id == IndependentChatJob.child_conversation_id,
        )
        .where(ConversationRun.id == run_id, IndependentChatJob.origin == "agent")
        .exists()
    )
    parked = literal(PARKED_UNTIL, type_=DateTime(timezone=True))
    return case((task_run, parked), else_=service.queue_clock(db))


def _aware(moment: datetime) -> datetime:
    return moment if moment.tzinfo is not None else moment.replace(tzinfo=UTC)


def is_parked(job: Job) -> bool:
    return job.state == "queued" and _aware(job.run_after) >= PARKED_UNTIL


async def turn_taken_at(
    db: AsyncSession, context: OrgContext, run_id: uuid.UUID
) -> datetime | None:
    """When ``run_id`` was let start (naive UTC); ``None`` while it waits for its turn."""
    row = (
        await db.execute(
            select(Job.state, Job.run_after).where(
                Job.tenant_id == context.tenant_id,
                Job.type == RUN_JOB,
                Job.idempotency_key == str(run_id),
            )
        )
    ).first()
    if row is None:
        return datetime.min  # noqa: DTZ901 - compared with the run's naive UTC timestamps
    state, after = row
    if state == "queued" and _aware(after) >= PARKED_UNTIL:
        return None
    return _aware(after).astimezone(UTC).replace(tzinfo=None)


def _waiting(context: OrgContext, run_ids: list[uuid.UUID]):
    return (
        Job.tenant_id == context.tenant_id,
        Job.type == RUN_JOB,
        Job.idempotency_key.in_([str(run_id) for run_id in run_ids]),
        Job.state == "queued",
        Job.run_after >= PARKED_UNTIL,
    )


async def waiting_runs(
    db: AsyncSession, context: OrgContext, run_ids: list[uuid.UUID]
) -> dict[uuid.UUID, uuid.UUID]:
    """The runs among ``run_ids`` whose job still waits for a turn (run → job)."""
    if not run_ids:
        return {}
    rows = await db.execute(
        select(Job.idempotency_key, Job.id)
        .where(*_waiting(context, run_ids))
        .execution_options(autoflush=False)
    )
    return {uuid.UUID(str(key)): job_id for key, job_id in rows}


async def parent_of_run(
    db: AsyncSession, context: OrgContext, run_id: uuid.UUID
) -> uuid.UUID | None:
    """The conversation whose agent started the task ``run_id`` belongs to."""
    return await db.scalar(
        select(IndependentChatJob.parent_conversation_id)
        .join(
            ConversationRun,
            ConversationRun.conversation_id == IndependentChatJob.child_conversation_id,
        )
        .where(
            ConversationRun.id == run_id,
            IndependentChatJob.origin == "agent",
            private_scope_predicate(IndependentChatJob, context),
        )
    )


def waits_for_turn(db: AsyncSession) -> ColumnElement[bool]:
    """Whether the job of the ``ConversationRun`` in the enclosing query waits for a turn."""
    run = ConversationRun
    if is_postgres(db):
        same_run = Job.idempotency_key == cast(run.id, String)
    else:
        # SQLite stores UUID columns as hex without hyphens.
        same_run = func.replace(Job.idempotency_key, "-", "") == func.replace(
            cast(run.id, String), "-", ""
        )
    return (
        select(Job.id)
        .where(
            Job.tenant_id == run.tenant_id,
            Job.type == RUN_JOB,
            same_run,
            Job.state == "queued",
            Job.run_after >= PARKED_UNTIL,
        )
        .correlate(run)
        .exists()
    )


def _order(run: TaskRun) -> tuple[bool, datetime, str]:
    # A run the user's decision started continues work already begun.
    return (run.source != "resume", run.created_at, str(run.run_id))


async def release(db: AsyncSession, context: OrgContext, parent_id: uuid.UUID) -> list[uuid.UUID]:
    """Let waiting tasks of ``parent_id`` start while turns are free (caller commits).

    Serialized per company with the admission of new tasks, so two workers that end two
    runs at once never hand out the same turn.
    """
    if is_postgres(db):
        # Also called right after a job was issued, where the proof is no longer readable.
        await lock_run_capacity_last(db, context.tenant_id)
    runs = await agent_task_runs(db, parent_id, context)
    active = [run for run in runs if run.status in ("queued", "running", "canceling")]
    parked = await waiting_runs(db, context, [run.run_id for run in active])
    # A stopped task never starts: the queue recovery cancels the run it left waiting.
    waiting = sorted(
        (
            run
            for run in active
            if run.run_id in parked and run.status == "queued" and not run.stopped
        ),
        key=_order,
    )
    working = sum(run.run_id not in parked for run in active)
    free = await effective_limit(db, ASYNC_MAX_CONCURRENT, context) - working
    started = waiting[: max(free, 0)]
    if not started:
        return []
    await db.execute(
        update(Job)
        .where(
            Job.id.in_([parked[run.run_id] for run in started]),
            Job.state == "queued",
            Job.run_after >= PARKED_UNTIL,
        )
        .values(run_after=service.queue_clock(db))
        .execution_options(synchronize_session=False)
    )
    await wake.announce(db, wake.queue_key(RUN_JOB))
    return [run.run_id for run in started]


async def release_parent(parent_id: uuid.UUID, context: OrgContext) -> list[uuid.UUID]:
    async with tenant_session(context, maker=async_session) as db:
        started = await release(db, context, parent_id)
        await db.commit()
    return started


async def release_after_run(run_id: uuid.UUID, context: OrgContext) -> None:
    """Best effort right after a task's run ended; the queue recovery covers the rest."""
    try:
        async with tenant_session(context, maker=async_session) as db:
            parent_id = await parent_of_run(db, context, run_id)
            if parent_id is None:
                return
            await release(db, context, parent_id)
            await db.commit()
    except Exception:  # noqa: BLE001 - the queue recovery hands out what is still free
        logger.warning("task turn release deferred run_id=%s", run_id, exc_info=True)


_scan_after: uuid.UUID | None = None


async def recover_waiting() -> None:
    """Start what a stopped process left waiting and close jobs whose run will not start."""
    global _scan_after  # noqa: PLW0603 - where this process's scan of waiting jobs resumes
    # Not behind the installation's switch for agent inputs: a run that waits was accepted
    # while it was on, and nothing else would ever start or close it.
    query = (
        select(Job.id, Job.tenant_id, Job.org_id, Job.actor_id, Job.idempotency_key)
        .where(Job.type == RUN_JOB, Job.state == "queued", Job.run_after >= PARKED_UNTIL)
        .order_by(Job.id)
        .limit(_SCAN)
    )
    if _scan_after is not None:
        query = query.where(Job.id > _scan_after)
    async with platform_session("scheduler.async_task_turns", maker=async_session) as platform:
        rows = (await platform.execute(query)).all()
    _scan_after = rows[-1][0] if len(rows) == _SCAN else None
    by_owner: dict[OrgContext, dict[uuid.UUID, uuid.UUID]] = defaultdict(dict)
    for job_id, tenant_id, org_id, actor_id, key in rows:
        if actor_id is None or key is None:
            continue
        owner = OrgContext(org_id=org_id, tenant_id=tenant_id, user_id=actor_id)
        by_owner[owner][uuid.UUID(str(key))] = job_id
    for context, jobs in by_owner.items():
        try:
            await _recover_owner(context, jobs)
        except Exception:  # noqa: BLE001 - one owner must not stop the others
            logger.exception("task turn recovery failed tenant_id=%s", context.tenant_id)


async def _recover_owner(context: OrgContext, jobs: dict[uuid.UUID, uuid.UUID]) -> None:
    parked = (Job.state == "queued", Job.run_after >= PARKED_UNTIL)
    stopped = IndependentChatJob.cancel_requested_at.is_not(
        None
    ) | IndependentChatJob.timed_out_at.is_not(None)
    async with tenant_session(context, maker=async_session) as db:
        rows = await db.execute(
            select(
                ConversationRun.id,
                IndependentChatJob.parent_conversation_id,
                (ConversationRun.status == "queued") & stopped,
            )
            .outerjoin(
                IndependentChatJob,
                and_(
                    IndependentChatJob.child_conversation_id == ConversationRun.conversation_id,
                    IndependentChatJob.origin == "agent",
                    private_scope_predicate(IndependentChatJob, context),
                ),
            )
            .where(
                ConversationRun.id.in_(list(jobs)),
                ConversationRun.is_active,
                ConversationRun.status.in_(("queued", "canceling")),
                private_scope_predicate(ConversationRun, context),
            )
        )
        waiting: dict[uuid.UUID, uuid.UUID | None] = {}
        left: list[uuid.UUID] = []
        for run_id, parent_id, left_by_stopped_task in rows:
            waiting[run_id] = parent_id
            if left_by_stopped_task:
                left.append(run_id)
        gone = [job_id for run_id, job_id in jobs.items() if run_id not in waiting]
        if gone:
            # The run ended while it waited (cancelled, its conversation deleted): no
            # worker will ever claim this job, so nothing else would close it.
            await db.execute(
                update(Job)
                .where(Job.id.in_(gone), *parked)
                .values(state="canceled", finished_at=service.queue_clock(db))
                .execution_options(synchronize_session=False)
            )
        orphans = [jobs[run_id] for run_id, parent_id in waiting.items() if parent_id is None]
        if orphans:
            # The conversation that started the task is gone and its turns with it: the
            # run is handed to the workers like any other accepted run.
            await db.execute(
                update(Job)
                .where(Job.id.in_(orphans), *parked)
                .values(run_after=service.queue_clock(db))
                .execution_options(synchronize_session=False)
            )
            await wake.announce(db, wake.queue_key(RUN_JOB))
        for run_id in left:
            # Accepted just as its task was stopped (an approval decided while the task was
            # being cancelled): the stop did not see this run, and it will never get a turn.
            run = await lock_query(
                db,
                LockClass.RUN,
                select(ConversationRun)
                .where(ConversationRun.id == run_id)
                .with_for_update()
                .execution_options(populate_existing=True),
            )
            if run is not None and run.is_active and run.status == "queued":
                await request_cancel_run(db, run, reason="stop")
        if gone or orphans or left:
            await db.commit()
    for parent_id in dict.fromkeys(waiting.values()):
        if parent_id is not None:
            await release_parent(parent_id, context)
