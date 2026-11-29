"""The ``conversation.run`` job: a worker holds one accepted run until it has ended.

The job carries references only (the run, and the queued input it was claimed from). The
worker rebuilds everything else through the same reauthorizing launch the API uses, so a
run is started exactly as it would have been in the process that accepted it.

The job lease says which worker is responsible for the run; the run's own owner
generation still decides who may call the model, call tools and store. When a worker
dies its lease runs out, another worker claims the job and either starts the run (it
never began), takes it over (it was enrolled for recovery and went stale), or closes it
without replaying a run whose previous work cannot be recovered.
"""

from __future__ import annotations

import asyncio
import logging
import uuid
from datetime import UTC, datetime, timedelta
from typing import Any, Final

from sqlalchemy import func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.authz.org_context import OrgContext
from app.config import settings
from app.conversation_runs import site
from app.conversation_runs.site import RUN_JOB
from app.jobs import registry, service
from app.jobs.context import JobContext
from app.jobs.registry import JobFailed
from app.models.conversation_run import ConversationRun
from app.models.conversation_run_input import ConversationRunInput
from app.models.job import Job

logger = logging.getLogger(__name__)
_POLL_SECONDS: Final = 1.0
_START_TRIES: Final = 3
# A takeover that did not happen (not stale enough for its owner check, not enrolled, or
# refused) is not asked again every second.
_TAKEOVER_SECONDS: Final = 15.0


async def enqueue_run(
    db: AsyncSession,
    context: OrgContext,
    *,
    run_id: uuid.UUID,
    input_id: uuid.UUID | None = None,
) -> Job:
    """Hand ``run_id`` to the workers, in the caller's transaction. One job per run.

    The run of a background task waits for its turn among its parent's tasks
    (``app.async_tasks.slots``): its job is stored unclaimable and released from there.
    """
    from app.async_tasks import slots

    payload = {"run_id": str(run_id)}
    if input_id is not None:
        payload["input_id"] = str(input_id)
    job = await service.enqueue(
        db,
        context,
        service.EnqueueRequest(
            RUN_JOB,
            payload,
            resource_id=str(run_id),
            idempotency_key=str(run_id),
            # Starting over is the run's own business (its recovery attempts); the job only
            # needs enough claims to outlive the workers that die while holding it.
            max_attempts=settings.chat_run_recovery_max_attempts + 1,
            run_after=slots.start_time(db, run_id),
        ),
        actor_id=context.user_id,
    )
    if slots.is_parked(job):
        parent_id = await slots.parent_of_run(db, context, run_id)
        if parent_id is not None:
            await slots.release(db, context, parent_id)
    return job


async def enqueue_stored_run(db: AsyncSession, context: OrgContext, run_id: uuid.UUID) -> Job:
    """Hand a run that was accepted together with its stored input (a direct message)."""
    input_id = await db.scalar(
        select(ConversationRunInput.id).where(
            ConversationRunInput.run_id == run_id,
            ConversationRunInput.user_id == context.user_id,
        )
    )
    if input_id is None:
        raise RuntimeError("a run without a stored input cannot be handed to a worker")
    return await enqueue_run(db, context, run_id=run_id, input_id=input_id)


async def _state(
    context: JobContext,
    run_id: uuid.UUID,
    input_id: uuid.UUID | None,
) -> tuple[str, bool, datetime, str] | None:
    run = ConversationRun
    query = select(
        run.status,
        run.is_active,
        func.coalesce(run.heartbeat_at, run.started_at, run.created_at),
        run.source,
    ).where(
        run.id == run_id,
        run.user_id == context.actor_id,
        run.org_id == context.org_id,
        run.tenant_id == context.tenant_id,
        select(Job.id)
        .where(
            Job.id == context.job_id,
            Job.type == RUN_JOB,
            Job.idempotency_key == str(run_id),
            Job.state == "running",
            Job.attempts == context.attempt,
        )
        .exists(),
    )
    if input_id is not None:
        bound_input = (
            select(ConversationRunInput.id)
            .where(
                ConversationRunInput.id == input_id,
                ConversationRunInput.run_id == run.id,
                ConversationRunInput.user_id == run.user_id,
                ConversationRunInput.conversation_id == run.conversation_id,
            )
            .exists()
        )
        query = query.where(or_(run.is_active.is_(False), bound_input))
    async with context.session() as db:
        row = (await db.execute(query)).one_or_none()
    return None if row is None else (row[0], bool(row[1]), row[2], row[3])


async def _start(run_id: uuid.UUID, input_id: uuid.UUID | None) -> None:
    if input_id is not None:
        from app.services.conversation_run_queue_launch import launch_claimed_input_here

        await launch_claimed_input_here(input_id)
    else:
        from app.services.ag_ui_deferred_delivery import dispatch_ag_ui_run_here

        await dispatch_ag_ui_run_here(run_id)


async def _take_over(run_id: uuid.UUID) -> None:
    from app.services.conversation_run_creation_persistence import mark_stale_active_runs
    from app.services.conversation_run_prepared_recovery import terminalize_orphaned_prepared_runs
    from app.services.conversation_run_queue_worker import _session_factory
    from app.services.conversation_run_recovery import recover_stale_chat_runs

    stale_before = datetime.now(UTC).replace(tzinfo=None) - timedelta(
        seconds=settings.chat_run_job_lease_seconds
    )
    sessions = _session_factory()
    if await recover_stale_chat_runs(
        session_factory=sessions, stale_before=stale_before, run_id=run_id
    ):
        return
    if await terminalize_orphaned_prepared_runs(
        session_factory=sessions, stale_before=stale_before, run_id=run_id
    ):
        return
    async with sessions() as db:
        await mark_stale_active_runs(
            db,
            stale_before=stale_before,
            worker_instance_id=None,
            include_workerless=False,
            worker_run_id=run_id,
        )
        await db.commit()


async def run_job(context: JobContext) -> dict[str, Any]:
    # Graph tasks inherit this specific claim, including when dispatch or takeover
    # finishes after its worker has already lost database connectivity.
    run_id = uuid.UUID(str(context.payload["run_id"]))
    with site.holding_job_lease(run_id, context.lease_lost):
        return await _hold_run(context, run_id)


async def _hold_run(context: JobContext, run_id: uuid.UUID) -> dict[str, Any]:
    from app.services.conversation_run_worker import get_run_task_registry

    raw_input = context.payload.get("input_id")
    input_id = uuid.UUID(str(raw_input)) if raw_input else None
    tasks = get_run_task_registry()
    starts = 0
    next_takeover = 0.0
    while True:
        task = tasks.get(run_id)
        if task is not None:
            # The run records its own outcome; its task's exception is not the job's.
            if site.stopping():
                tasks.request_cancel(run_id, reason="shutdown")
            if context.lease_lost.is_set():
                return {"status": "lease_lost"}
            await asyncio.wait({task}, timeout=_POLL_SECONDS)
            continue
        if context.lease_lost.is_set():
            return {"status": "lease_lost"}
        state = await _state(context, run_id, input_id)
        if state is None:
            return {"status": "missing"}
        status, active, beat, source = state
        if not active:
            if source == "resume" and context.actor_id is not None:
                # The executor died before its finally block. Reconcile from the durable
                # terminal state before acknowledging the job, including on a retry.
                from app.approvals.waiters import settle_reclaimed

                await settle_reclaimed(
                    run_id,
                    status,
                    OrgContext(
                        tenant_id=context.tenant_id, org_id=context.org_id, user_id=context.actor_id
                    ),
                )
            return {"status": status}
        if context.lease_lost.is_set():
            return {"status": "lease_lost"}
        if site.stopping():
            raise JobFailed("worker_stopping", "the worker is shutting down", retry=True)
        if status == "queued":
            if starts >= _START_TRIES:
                raise JobFailed("run_not_started", "the run could not be started", retry=True)
            starts += 1
            await _start(run_id, input_id)
            if tasks.get(run_id) is None:
                await asyncio.sleep(_POLL_SECONDS)
            continue
        # Running or stopping somewhere else: the worker that held this job before us.
        stale_before = datetime.now(UTC).replace(tzinfo=None) - timedelta(
            seconds=settings.chat_run_job_lease_seconds
        )
        if beat <= stale_before and asyncio.get_running_loop().time() >= next_takeover:
            await _take_over(run_id)
            next_takeover = asyncio.get_running_loop().time() + _TAKEOVER_SECONDS
            continue
        await asyncio.sleep(_POLL_SECONDS)


def register_jobs() -> None:
    if registry.get(RUN_JOB) is None:
        registry.register(
            registry.JobType(
                RUN_JOB,
                run_job,
                lease_seconds=settings.chat_run_job_lease_seconds,
                max_attempts=settings.chat_run_recovery_max_attempts + 1,
            )
        )
