"""A trigger firing as a ``trigger.run`` job: the scheduler and "run now" only record that
the trigger fired; a run worker claims, materializes, invokes and delivers it.

The job carries the trigger's id and nothing else. The worker runs the same
``execute_trigger`` the scheduler ran, so the actor, authorization, policy version, spend
attribution and the approval wait are decided exactly as before, in the worker.

A firing is executed at most once. When a worker dies holding the job, the next worker
does not start the trigger again if the first one already accepted a run for this firing:
the model and its tools may have been called, and a trigger's tools write outside Moldy.
A run that was accepted and lost is closed by the run's own stale sweep, as a firing the
API process lost always was.
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.authz.org_context import OrgContext
from app.config import settings
from app.conversation_runs import site
from app.conversation_runs.site import TRIGGER_JOB
from app.database import async_session, platform_session, platform_sessions
from app.exceptions import AppError
from app.jobs import registry, service
from app.jobs.context import JobContext
from app.jobs.registry import JobFailed
from app.models.agent_trigger import AgentTrigger
from app.models.agent_trigger_run import AgentTriggerRun
from app.models.job import Job
from app.services.trigger_schedule_service import TriggerRunInFlightError


def _request(trigger_id: uuid.UUID, *, force: bool) -> service.EnqueueRequest:
    return service.EnqueueRequest(
        TRIGGER_JOB,
        {
            "trigger_id": str(trigger_id),
            "force": force,
            "fired_at": datetime.now(UTC).isoformat(),
        },
        resource_id=str(trigger_id),
        # A second claim only finds out what the first one did (see the module docstring).
        max_attempts=2,
    )


async def _handed() -> bool:
    sessions = platform_sessions("scheduler.trigger_dispatch", maker=async_session)
    return await site.runs_on_worker(sessions, TRIGGER_JOB)


async def hand_firing_to_workers(trigger_id: uuid.UUID) -> uuid.UUID | None:
    """Record a scheduled firing for the run workers. ``None``: it runs in this process."""
    if not await _handed():
        return None
    async with platform_session("scheduler.trigger_dispatch", maker=async_session) as db:
        owner = (
            await db.execute(
                select(AgentTrigger.tenant_id, AgentTrigger.org_id, AgentTrigger.user_id).where(
                    AgentTrigger.id == trigger_id
                )
            )
        ).one_or_none()
        if owner is None:
            return None  # the executor logs and skips a trigger that is gone
        context = OrgContext(org_id=owner.org_id, tenant_id=owner.tenant_id, user_id=owner.user_id)
        job = await service.enqueue(
            db, context, _request(trigger_id, force=False), actor_id=owner.user_id
        )
        await db.commit()
        return job.id


async def enqueue_run_now(
    db: AsyncSession, context: OrgContext, trigger_id: uuid.UUID
) -> Job | None:
    """Record "run now" in the caller's transaction. ``None``: it runs in this process."""
    if not await _handed():
        return None
    return await service.enqueue(
        db, context, _request(trigger_id, force=True), actor_id=context.user_id
    )


async def run_now(
    db: AsyncSession, context: OrgContext, trigger_id: uuid.UUID
) -> tuple[bool, AgentTriggerRun | None]:
    """ "Run now" through a run worker: ``(handled, run)``. Not handled: it runs here.

    The caller's transaction is committed with the job, and the call returns when the
    worker has finished the firing: the response is still the finished run.
    """
    job = await enqueue_run_now(db, context, trigger_id)
    if job is None:
        return False, None
    await db.commit()
    job = await service.wait_job(db, job)
    result = job.result or {}
    if job.state != "succeeded":
        raise AppError(
            "TRIGGER_RUN_FAILED", "스케줄을 실행하지 못했습니다. 잠시 후 다시 시도하세요", 500
        )
    run_id = result.get("trigger_run_id")
    if result.get("status") == "in_flight":
        raise TriggerRunInFlightError(uuid.UUID(run_id))
    return True, await db.get(AgentTriggerRun, uuid.UUID(run_id)) if run_id else None


async def _accepted_since(
    context: JobContext, trigger_id: uuid.UUID, fired_at: datetime
) -> AgentTriggerRun | None:
    since = fired_at.astimezone(UTC).replace(tzinfo=None)
    async with context.session() as db:
        return await db.scalar(
            select(AgentTriggerRun)
            .where(AgentTriggerRun.trigger_id == trigger_id, AgentTriggerRun.created_at >= since)
            .order_by(AgentTriggerRun.created_at.desc())
            .limit(1)
        )


def _result(run: AgentTriggerRun | None, **more: Any) -> dict[str, Any]:
    if run is None:
        return {"trigger_run_id": None, "status": "skipped", **more}
    return {"trigger_run_id": str(run.id), "status": run.status, **more}


async def run_trigger_job(context: JobContext) -> dict[str, Any]:
    from app.agent_runtime.trigger_executor import execute_trigger

    trigger_id = uuid.UUID(str(context.payload["trigger_id"]))
    force = bool(context.payload.get("force"))
    if context.attempt > 1:
        fired_at = datetime.fromisoformat(str(context.payload["fired_at"]))
        accepted = await _accepted_since(context, trigger_id, fired_at)
        if accepted is not None:
            return _result(accepted, repeated=True)
    try:
        run = await execute_trigger(str(trigger_id), force=force)
    except TriggerRunInFlightError as busy:
        return {"trigger_run_id": str(busy.run_id), "status": "in_flight"}
    except Exception as error:
        # The executor records a failed run itself. Whatever escapes it may have called
        # the model or a tool already: the firing is not started over.
        raise JobFailed("trigger_run_failed", type(error).__name__, retry=False) from error
    return _result(run)


def register_jobs() -> None:
    if registry.get(TRIGGER_JOB) is None:
        registry.register(
            registry.JobType(
                TRIGGER_JOB,
                run_trigger_job,
                lease_seconds=settings.chat_run_job_lease_seconds,
                max_attempts=2,
            )
        )
