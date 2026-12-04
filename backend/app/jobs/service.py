"""Queue operations on ``jobs`` rows: enqueue, claim, heartbeat, finish, retry, cancel.

* Enqueue runs in the requester's company session; the same ``(type, idempotency_key)``
  in a company returns the existing job instead of a second one.
* Claim runs in a platform session (the worker serves every company): one row is taken
  with ``FOR UPDATE SKIP LOCKED`` so two workers never take the same job, and a running
  row whose lease ran out (its worker died) is taken again as a new attempt.
* Everything after the claim (heartbeat, progress, result) is written in the job's company
  session, and only by the worker that holds the claim (``locked_by``).
"""

from __future__ import annotations

import asyncio
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any, Final, cast

from sqlalchemy import (
    ColumnElement,
    CursorResult,
    DateTime,
    and_,
    func,
    insert,
    literal,
    or_,
    select,
    update,
)
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.dialects.sqlite import insert as sqlite_insert
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import aliased, defer

from app.authz.org_context import OrgContext
from app.authz.scoping import private_scope_predicate
from app.database import is_postgres
from app.exceptions import NotFoundError
from app.jobs import registry, wake
from app.models.conversation import ROOM_SOURCE, Conversation
from app.models.conversation_run import ConversationRun
from app.models.job import TERMINAL_STATES, Job, JobWorker

# Retry delays grow with each attempt and stop growing at the last one.
_BACKOFF_SECONDS: Final = (10, 60, 300, 900)
_MESSAGE_LIMIT: Final = 500
# Between two reads of a job someone waits for: while wakes arrive, and while they do not.
_WAIT_HEARD_SECONDS: Final = 5.0
_WAIT_UNHEARD_SECONDS: Final = 1.0


def is_finished(state: str) -> bool:
    return state in TERMINAL_STATES


async def owned_job(db: AsyncSession, job_id: uuid.UUID, context: OrgContext) -> Job:
    """The requester's own job in their organization; anything else is the same 404."""
    from app.conversation_runs.site import CHAT_JOBS, ROOM_JOBS

    owned = select(Job).where(
        Job.id == job_id,
        Job.tenant_id == context.tenant_id,
        Job.org_id == context.org_id,
        Job.actor_id == context.user_id,
        Job.type.not_in(ROOM_JOBS),
    )
    ref = (await db.execute(owned.with_only_columns(Job.type, Job.resource_id))).one_or_none()
    missing = NotFoundError("JOB_NOT_FOUND", "작업을 찾을 수 없습니다")
    if ref is None:
        raise missing
    owned = owned.where(Job.type == ref.type)
    if ref.type in CHAT_JOBS:
        # A legacy or incorrectly typed job can still reference a Room run.
        # Check its parent before reading progress and result fields.
        try:
            run_id = uuid.UUID(ref.resource_id or "")
        except ValueError:
            raise missing from None
        personal_run = (
            select(ConversationRun.id)
            .join(Conversation, Conversation.id == ConversationRun.conversation_id)
            .where(
                ConversationRun.id == run_id,
                private_scope_predicate(ConversationRun, context),
                private_scope_predicate(Conversation, context),
                Conversation.source != ROOM_SOURCE,
            )
            .exists()
        )
        owned = owned.where(
            Job.resource_id == str(run_id), Job.idempotency_key == str(run_id), personal_run
        )
    job = await db.scalar(owned)
    if job is None:
        raise missing
    return job


def now() -> datetime:
    return datetime.now(UTC)


def queue_clock(db: AsyncSession, *, offset: timedelta = timedelta()) -> ColumnElement[datetime]:
    """The shared clock for a queue statement, including due and liveness predicates."""
    if is_postgres(db):
        clock = func.statement_timestamp(type_=DateTime(timezone=True))
        return clock + offset if offset else clock
    return literal(now() + offset, type_=DateTime(timezone=True))


def _aware(value: datetime | None) -> datetime | None:
    """SQLite gives timestamps back without a zone; they were written in UTC."""
    if value is None or value.tzinfo is not None:
        return value
    return value.replace(tzinfo=UTC)


@dataclass(frozen=True, slots=True)
class EnqueueRequest:
    type: str
    payload: dict[str, Any]
    resource_id: str | None = None
    idempotency_key: str | None = None
    max_attempts: int = 3
    # A moment, or an expression the storing statement evaluates.
    run_after: datetime | ColumnElement[datetime] | None = None


async def enqueue(
    db: AsyncSession, context: OrgContext, request: EnqueueRequest, *, actor_id: uuid.UUID | None
) -> Job:
    """Add a job for ``context``'s company and organization (committed by the caller)."""
    if request.idempotency_key is not None:
        existing = await _by_key(db, context.tenant_id, request.type, request.idempotency_key)
        if existing is not None:
            return existing
    create = insert(Job).values(
        tenant_id=context.tenant_id,
        org_id=context.org_id,
        actor_id=actor_id,
        type=request.type,
        resource_id=request.resource_id,
        idempotency_key=request.idempotency_key,
        payload=request.payload,
        max_attempts=request.max_attempts,
        run_after=request.run_after if request.run_after is not None else queue_clock(db),
    )
    try:
        async with db.begin_nested():
            job = (await db.scalars(create.returning(Job))).one()
    except IntegrityError:
        # Another request enqueued the same key at the same time: return that one.
        if request.idempotency_key is None:
            raise
        existing = await _by_key(db, context.tenant_id, request.type, request.idempotency_key)
        if existing is None:
            raise
        return existing
    await wake.announce(db, wake.queue_key(request.type))
    return job


async def _by_key(db: AsyncSession, tenant_id: uuid.UUID, job_type: str, key: str) -> Job | None:
    return await db.scalar(
        select(Job).where(
            Job.tenant_id == tenant_id, Job.type == job_type, Job.idempotency_key == key
        )
    )


@dataclass(frozen=True, slots=True)
class Claim:
    """What the worker needs to open the job's company session."""

    job_id: uuid.UUID
    tenant_id: uuid.UUID
    org_id: uuid.UUID
    actor_id: uuid.UUID | None
    type: str
    attempt: int
    lease_deadline: float  # this process's monotonic deadline for the confirmed lease


async def claim(
    db: AsyncSession,
    *,
    worker_id: str,
    types: tuple[str, ...],
    lease: dict[str, int],
    at: datetime | None = None,
) -> Claim | None:
    """Take the next runnable job, closing expired or canceled jobs along the way."""
    while True:
        claims, full_batch = await claim_batch(
            db, worker_id=worker_id, types=types, lease=lease, limit=1, at=at
        )
        if claims or not full_batch:
            return claims[0] if claims else None


async def claim_batch(
    db: AsyncSession,
    *,
    worker_id: str,
    types: tuple[str, ...],
    lease: dict[str, int],
    limit: int,
    at: datetime | None = None,
) -> tuple[list[Claim], bool]:
    """Claim up to the worker's free slots in one transaction; report if the scan filled."""
    if not types or limit <= 0:
        return [], False
    clock = literal(at) if at is not None else queue_clock(db)
    due = or_(
        and_(Job.state == "queued", Job.run_after <= clock),
        and_(Job.state == "running", Job.lease_until < clock),
    )
    started = asyncio.get_running_loop().time()
    rows = (
        await db.execute(
            select(Job, clock)
            .where(Job.type.in_(types), due)
            .order_by(Job.run_after, Job.created_at, Job.id)
            .limit(limit)
            # Handlers load the payload under the company's RLS scope after commit.
            .options(defer(Job.payload, raiseload=True), defer(Job.result, raiseload=True))
            .with_for_update(skip_locked=True)
        )
    ).all()
    claims = []
    for job, moment in rows:
        if job.state == "running" and job.attempts >= job.max_attempts:
            _finish(
                job,
                "failed",
                at=moment,
                code="lease_expired",
                message="the worker stopped responding",
            )
            await wake.announce(db, wake.job_key(job.id))
            continue
        if job.cancel_requested:
            _finish(job, "canceled", at=moment)
            await wake.announce(db, wake.job_key(job.id))
            continue
        seconds = lease.get(job.type, 120)
        job.state = "running"
        job.attempts += 1
        if job.attempts == 1:
            definition = registry.get(job.type)
            if definition is not None and definition.first_claim_note is not None:
                job.progress_note = definition.first_claim_note(job.id)
        job.locked_by = worker_id
        job.lease_until = moment + timedelta(seconds=seconds)
        job.heartbeat_at = moment
        claims.append(
            Claim(
                job.id,
                job.tenant_id,
                job.org_id,
                job.actor_id,
                job.type,
                job.attempts,
                started + seconds,
            )
        )
    await db.commit()
    return claims, len(rows) == limit


async def _held(
    db: AsyncSession, job_id: uuid.UUID, worker_id: str, attempt: int | None
) -> tuple[Job, datetime] | None:
    """Lock the claim, then sample the clock: waiting for this lock can exhaust the lease."""
    query = select(Job).where(Job.id == job_id, Job.locked_by == worker_id, Job.state == "running")
    if attempt is not None:
        query = query.where(Job.attempts == attempt)
    locked = aliased(Job, query.with_for_update().cte("locked_job"))
    # In PostgreSQL the row-locking CTE executes before the outer clock_timestamp().
    clock = (
        func.clock_timestamp(type_=DateTime(timezone=True)) if is_postgres(db) else queue_clock(db)
    )
    row = (
        await db.execute(select(locked, clock).execution_options(populate_existing=True))
    ).one_or_none()
    if row is None:
        return None
    job, moment = row
    moment = moment.replace(tzinfo=UTC) if moment.tzinfo is None else moment
    until = _aware(job.lease_until)
    if attempt is not None and (until is None or until <= moment):
        return None
    return job, moment


async def heartbeat(
    db: AsyncSession,
    job_id: uuid.UUID,
    worker_id: str,
    *,
    lease_seconds: int,
    attempt: int | None = None,
    progress: int | None = None,
    note: str | None = None,
) -> bool | None:
    """Extend the lease (company session; commits). ``None``: the claim was lost.

    Returns whether someone asked to cancel the job.
    """
    held = await _held(db, job_id, worker_id, attempt)
    if held is None:
        await db.commit()
        return None
    job, moment = held
    job.heartbeat_at = moment
    job.lease_until = moment + timedelta(seconds=lease_seconds)
    if progress is not None:
        job.progress = max(0, min(100, progress))
    if note is not None:
        job.progress_note = note[:200]
    canceled = job.cancel_requested
    await db.commit()
    return canceled


def _finish(
    job: Job,
    state: str,
    *,
    at: datetime | None = None,
    result: dict[str, Any] | None = None,
    code: str | None = None,
    message: str | None = None,
) -> None:
    job.state = state
    job.locked_by = None
    job.lease_until = None
    job.finished_at = at or now()
    if state == "succeeded":
        job.progress = 100
        job.result = result
    job.error_code = code
    job.error_message = message[:_MESSAGE_LIMIT] if message else None


async def succeed(
    db: AsyncSession,
    job_id: uuid.UUID,
    worker_id: str,
    result: dict[str, Any] | None,
    *,
    attempt: int | None = None,
) -> bool:
    held = await _held(db, job_id, worker_id, attempt)
    if held is None:
        await db.commit()
        return False
    job, moment = held
    _finish(job, "succeeded", at=moment, result=result)
    await wake.announce(db, wake.job_key(job.id))
    await db.commit()
    return True


async def defer_start(db: AsyncSession, job_id: uuid.UUID, worker_id: str, *, attempt: int) -> None:
    """Release a claim that could not start work. A paused job keeps its failure budget."""
    held = await _held(db, job_id, worker_id, attempt)
    if held is not None:
        job, moment = held
        if job.cancel_requested:
            _finish(job, "canceled", at=moment)
            await wake.announce(db, wake.job_key(job.id))
        else:
            job.state = "queued"
            job.locked_by = None
            job.lease_until = None
            job.run_after = moment + timedelta(seconds=15)
            # Attempts fence late completions even when the same worker claims again.
            job.max_attempts += 1
    await db.commit()


async def fail(
    db: AsyncSession,
    job_id: uuid.UUID,
    worker_id: str,
    *,
    code: str,
    message: str,
    retry: bool,
    attempt: int | None = None,
) -> str | None:
    """Queue another attempt after a delay, or end the job. Returns the new state."""
    held = await _held(db, job_id, worker_id, attempt)
    if held is None:
        await db.commit()
        return None
    job, moment = held
    if retry and job.attempts < job.max_attempts and not job.cancel_requested:
        delay = _BACKOFF_SECONDS[min(job.attempts - 1, len(_BACKOFF_SECONDS) - 1)]
        job.state = "queued"
        job.locked_by = None
        job.lease_until = None
        job.run_after = moment + timedelta(seconds=delay)
        job.error_code = code
        job.error_message = message[:_MESSAGE_LIMIT]
    else:
        _finish(job, "failed", at=moment, code=code, message=message)
        await wake.announce(db, wake.job_key(job.id))
    state = job.state
    await db.commit()
    return state


async def canceled(
    db: AsyncSession, job_id: uuid.UUID, worker_id: str, *, attempt: int | None = None
) -> bool:
    held = await _held(db, job_id, worker_id, attempt)
    if held is None:
        await db.commit()
        return False
    job, moment = held
    _finish(job, "canceled", at=moment)
    await wake.announce(db, wake.job_key(job.id))
    await db.commit()
    return True


async def request_cancel(db: AsyncSession, job: Job) -> Job:
    """A queued job ends now; a running one is told on its next heartbeat (caller commits)."""
    if job.state in TERMINAL_STATES:
        return job
    if job.state == "queued":
        _finish(job, "canceled")
        await wake.announce(db, wake.job_key(job.id))
    else:
        job.cancel_requested = True
    await db.flush()
    return job


async def withdraw_queued(db: AsyncSession, job: Job) -> bool:
    """End a job nobody has claimed (commits). ``False``: a worker took it meanwhile."""
    result = await db.execute(
        update(Job)
        .where(Job.id == job.id, Job.state == "queued")
        .values(state="canceled", finished_at=queue_clock(db), locked_by=None, lease_until=None)
        .execution_options(synchronize_session=False)
    )
    withdrawn = cast("CursorResult[Any]", result).rowcount == 1
    if withdrawn:
        await wake.announce(db, wake.job_key(job.id))
    await db.commit()
    return withdrawn


async def wait_job(db: AsyncSession, job: Job, *, seconds: float | None = None) -> Job:
    """``job`` once it has ended, or as it stands after ``seconds`` (``None``: no limit).

    The caller's session must not hold uncommitted work: each read ends its transaction
    so the wait does not pin a snapshot or a row.
    """
    loop = asyncio.get_running_loop()
    deadline = None if seconds is None else loop.time() + seconds
    with wake.Waiter(wake.job_key(job.id)) as waiter:
        while True:
            await db.refresh(job)
            await db.commit()
            if job.state in TERMINAL_STATES:
                return job
            remaining = None if deadline is None else deadline - loop.time()
            if remaining is not None and remaining <= 0:
                return job
            pause = wake.poll_seconds(_WAIT_UNHEARD_SECONDS, _WAIT_HEARD_SECONDS)
            await waiter.wait(pause if remaining is None else min(pause, remaining))


async def record_worker(
    db: AsyncSession,
    worker_id: str,
    *,
    hostname: str,
    types: tuple[str, ...],
    started: datetime,
    commit: bool = True,
) -> None:
    """Renew the worker's presence. The claim loop can commit it with its first scan."""
    write = pg_insert if is_postgres(db) else sqlite_insert
    clock = queue_clock(db)
    statement = write(JobWorker).values(
        worker_id=worker_id,
        hostname=hostname,
        job_types=list(types),
        started_at=started,
        heartbeat_at=clock,
    )
    upsert = statement.on_conflict_do_update(
        index_elements=[JobWorker.worker_id],
        set_={"heartbeat_at": clock, "job_types": statement.excluded.job_types},
    )
    # Callers can already hold this worker in the session's identity map.
    (
        await db.scalars(upsert.returning(JobWorker), execution_options={"populate_existing": True})
    ).one()
    if commit:
        await db.commit()


async def forget_worker(db: AsyncSession, worker_id: str) -> None:
    row = await db.get(JobWorker, worker_id)
    if row is not None:
        await db.delete(row)
    await db.commit()


def heartbeat_age(row: JobWorker, *, at: datetime | None = None) -> timedelta:
    beat = _aware(row.heartbeat_at) or now()
    return (at or now()) - beat


@dataclass(frozen=True, slots=True)
class QueueSummary:
    queued: int
    running: int
    overdue: int  # queued and due for longer than OVERDUE
    failed_last_day: int


OVERDUE: Final = timedelta(minutes=1)


async def workers(db: AsyncSession) -> list[JobWorker]:
    """Every worker heartbeat row, newest beat first (platform session)."""
    rows = await db.execute(select(JobWorker).order_by(JobWorker.heartbeat_at.desc()))
    return list(rows.scalars())


async def queue_summary(db: AsyncSession, *, at: datetime | None = None) -> QueueSummary:
    """Counts across every company (platform session): what the operator status shows."""
    moment = at or now()
    rows = await db.execute(
        select(
            func.count().filter(Job.state == "queued"),
            func.count().filter(Job.state == "running"),
            func.count().filter(and_(Job.state == "queued", Job.run_after < moment - OVERDUE)),
            func.count().filter(
                and_(Job.state == "failed", Job.finished_at >= moment - timedelta(days=1))
            ),
        )
    )
    queued, running, overdue, failed = rows.one()
    return QueueSummary(int(queued), int(running), int(overdue), int(failed))
