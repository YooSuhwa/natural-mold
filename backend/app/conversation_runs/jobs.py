"""The ``conversation.run`` job: a worker holds one accepted run until it has ended.

The job carries references only (the run, and the queued input it was claimed from). The
worker rebuilds everything else through the same reauthorizing launch the API uses, so a
run is started exactly as it would have been in the process that accepted it.

The job lease says which worker is responsible for the run; the run's own owner
generation still decides who may call the model, call tools and store. When a worker
dies its lease runs out, another worker claims the job and either starts the run (it
never began), takes it over (it was enrolled for recovery and went stale), or waits for
the stale sweep to end it.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import uuid
from datetime import UTC, datetime, timedelta
from typing import Any, Final

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.authz.org_context import OrgContext
from app.config import settings
from app.conversation_runs import site
from app.conversation_runs.site import RUN_JOB
from app.jobs import registry, service
from app.jobs.context import JobContext
from app.jobs.registry import JobFailed
from app.models.conversation_run import ConversationRun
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
    """Hand ``run_id`` to the workers, in the caller's transaction. One job per run."""
    payload = {"run_id": str(run_id)}
    if input_id is not None:
        payload["input_id"] = str(input_id)
    return await service.enqueue(
        db,
        context,
        service.EnqueueRequest(
            RUN_JOB,
            payload,
            resource_id=str(run_id),
            idempotency_key=str(run_id),
            # Starting over is the run's own business (its recovery attempts); the job only
            # needs enough claims to outlive the workers that die while holding it.
            max_attempts=settings.chat_run_recovery_max_attempts + 4,
        ),
        actor_id=context.user_id,
    )


async def _state(context: JobContext, run_id: uuid.UUID) -> tuple[str, bool, datetime] | None:
    async with context.session() as db:
        row = (
            await db.execute(
                select(
                    ConversationRun.status,
                    ConversationRun.is_active,
                    func.coalesce(
                        ConversationRun.heartbeat_at,
                        ConversationRun.started_at,
                        ConversationRun.created_at,
                    ),
                ).where(ConversationRun.id == run_id)
            )
        ).one_or_none()
    return None if row is None else (row[0], bool(row[1]), row[2])


async def _start(run_id: uuid.UUID, input_id: uuid.UUID | None) -> None:
    if input_id is not None:
        from app.services.conversation_run_queue_launch import launch_claimed_input_here

        await launch_claimed_input_here(input_id)
    else:
        from app.services.ag_ui_deferred_delivery import dispatch_ag_ui_run_here

        await dispatch_ag_ui_run_here(run_id)


async def _take_over(run_id: uuid.UUID) -> None:
    from app.services.conversation_run_queue_worker import _session_factory
    from app.services.conversation_run_recovery import recover_stale_chat_runs

    stale_before = datetime.now(UTC).replace(tzinfo=None) - timedelta(
        seconds=settings.chat_run_stale_after_seconds
    )
    await recover_stale_chat_runs(
        session_factory=_session_factory(), stale_before=stale_before, run_id=run_id
    )


async def run_job(context: JobContext) -> dict[str, Any]:
    from app.services.conversation_run_worker import get_run_task_registry

    run_id = uuid.UUID(str(context.payload["run_id"]))
    raw_input = context.payload.get("input_id")
    input_id = uuid.UUID(str(raw_input)) if raw_input else None
    tasks = get_run_task_registry()
    starts = 0
    while True:
        task = tasks.get(run_id)
        if task is not None:
            # The run records its own outcome; its task's exception is not the job's.
            with contextlib.suppress(Exception):
                await asyncio.wait({task})
            continue
        if site.stopping():
            # Nothing of this run executes here: let a worker that stays take the job.
            raise JobFailed("worker_stopping", "the worker is shutting down", retry=True)
        state = await _state(context, run_id)
        if state is None:
            return {"status": "missing"}
        status, active, beat = state
        if not active:
            return {"status": status}
        if status == "queued":
            if starts >= _START_TRIES:
                raise JobFailed("run_not_started", "the run could not be started", retry=True)
            starts += 1
            await _start(run_id, input_id)
            if site.stopping() and tasks.get(run_id) is not None:
                # Started while the worker was already ending its runs: end this one too.
                tasks.request_cancel(run_id, reason="shutdown")
            if tasks.get(run_id) is None:
                await asyncio.sleep(_POLL_SECONDS)
            continue
        # Running or stopping somewhere else: the worker that held this job before us.
        stale_before = datetime.now(UTC).replace(tzinfo=None) - timedelta(
            seconds=settings.chat_run_stale_after_seconds
        )
        if beat <= stale_before:
            await _take_over(run_id)
            if tasks.get(run_id) is not None:
                continue
            await asyncio.sleep(_TAKEOVER_SECONDS)
            continue
        await asyncio.sleep(_POLL_SECONDS)


def register_jobs() -> None:
    if registry.get(RUN_JOB) is None:
        registry.register(
            registry.JobType(
                RUN_JOB,
                run_job,
                lease_seconds=settings.chat_run_job_lease_seconds,
                max_attempts=settings.chat_run_recovery_max_attempts + 4,
            )
        )
