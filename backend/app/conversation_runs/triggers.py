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

import asyncio
import json
import uuid
from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy import func, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.authz.org_context import OrgContext
from app.config import settings
from app.conversation_runs import site
from app.conversation_runs.lifecycle import wait_handed_job
from app.conversation_runs.site import TRIGGER_JOB
from app.database import async_session, platform_session, platform_sessions
from app.exceptions import AppError
from app.jobs import registry, service
from app.jobs.context import JobContext
from app.jobs.registry import JobFailed
from app.models.agent_trigger import AgentTrigger
from app.models.agent_trigger_run import AgentTriggerRun
from app.models.job import Job
from app.services.trigger_schedule_service import TriggerRunInFlightError, get_trigger_run


def _request(
    trigger_id: uuid.UUID, *, force: bool, occurrence: str | None
) -> service.EnqueueRequest:
    return service.EnqueueRequest(
        TRIGGER_JOB,
        {
            "trigger_id": str(trigger_id),
            "force": force,
            "fired_at": datetime.now(UTC).isoformat(),
        },
        resource_id=str(trigger_id),
        idempotency_key=f"{trigger_id}:{occurrence}" if occurrence is not None else None,
        # A second claim only finds out what the first one did (see the module docstring).
        max_attempts=2,
    )


_NOTE = "run:"
_LATE = timedelta(seconds=settings.chat_run_stale_after_seconds)


async def _handed() -> bool:
    sessions = platform_sessions("scheduler.trigger_dispatch", maker=async_session)
    return await site.runs_on_worker(sessions, TRIGGER_JOB)


def scheduled_request(trigger_id: uuid.UUID, schedule_fingerprint: str) -> service.EnqueueRequest:
    try:
        definition = json.loads(schedule_fingerprint)
    except ValueError:
        definition = None
    occurrence = None
    if isinstance(definition, dict) and definition.get("trigger_type") == "one_time":
        config = definition.get("schedule_config")
        occurrence = config.get("scheduled_at") if isinstance(config, dict) else None
        if not isinstance(occurrence, str) or not occurrence:
            raise ValueError("A one-time firing needs its persisted scheduled_at")
    return _request(trigger_id, force=False, occurrence=occurrence)


async def hand_firing_to_workers(
    trigger_id: uuid.UUID, schedule_fingerprint: str
) -> uuid.UUID | None:
    """Record a scheduled firing for the run workers. ``None``: it runs in this process."""
    handed = await _handed()
    request = scheduled_request(trigger_id, schedule_fingerprint)
    if not handed and request.idempotency_key is None:
        return None
    async with platform_session("scheduler.trigger_dispatch", maker=async_session) as db:
        if not handed:
            return await db.scalar(
                select(Job.id).where(
                    Job.type == TRIGGER_JOB, Job.idempotency_key == request.idempotency_key
                )
            )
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
        job = await service.enqueue(db, context, request, actor_id=owner.user_id)
        await db.commit()
        return job.id


async def enqueue_run_now(
    db: AsyncSession, context: OrgContext, trigger_id: uuid.UUID
) -> Job | None:
    """Record "run now" in the caller's transaction. ``None``: it runs in this process."""
    if not await _handed():
        return None
    return await service.enqueue(
        db, context, _request(trigger_id, force=True, occurrence=None), actor_id=context.user_id
    )


async def run_now(
    db: AsyncSession, context: OrgContext, trigger_id: uuid.UUID
) -> tuple[bool, AgentTriggerRun | None]:
    """ "Run now" through a run worker: ``(handled, run)``. Not handled: it runs here.

    The caller's transaction is committed with the job, and the call returns when the
    worker has finished the firing: the response is still the finished run. When the
    workers that take trigger firings are gone before one claimed the job, the job is
    taken back and the caller runs the trigger itself.
    """
    job = await enqueue_run_now(db, context, trigger_id)
    if job is None:
        return False, None
    await db.commit()
    ended = await wait_handed_job(
        db, job, platform=platform_sessions("scheduler.trigger_dispatch", maker=async_session)
    )
    if ended is None:
        return False, None
    result = ended.result or {}
    if ended.state != "succeeded":
        raise AppError(
            "TRIGGER_RUN_FAILED", "스케줄을 실행하지 못했습니다. 잠시 후 다시 시도하세요", 500
        )
    run_id = result.get("trigger_run_id")
    if result.get("status") == "in_flight":
        raise TriggerRunInFlightError(uuid.UUID(run_id))
    run = (
        await get_trigger_run(db, trigger_id, context.user_id, uuid.UUID(run_id))
        if run_id
        else None
    )
    return True, run


def _firing_note(job_id: uuid.UUID) -> str:
    return f"{_NOTE}{job_id}"


def _result(run: AgentTriggerRun | None, **more: Any) -> dict[str, Any]:
    if run is None:
        return {"trigger_run_id": None, "status": "skipped", **more}
    return {"trigger_run_id": str(run.id), "status": run.status, **more}


async def run_trigger_job(context: JobContext) -> dict[str, Any]:
    from app.agent_runtime.trigger_executor import execute_trigger

    trigger_id = uuid.UUID(str(context.payload["trigger_id"]))
    force = bool(context.payload.get("force"))
    async with context.session() as db:
        state = (
            await db.execute(
                select(Job.progress_note, Job.created_at, func.now(), Job.idempotency_key).where(
                    Job.id == context.job_id,
                    Job.state == "running",
                    Job.attempts == context.attempt,
                )
            )
        ).one_or_none()
        if state is None:
            return {"status": "superseded"}
        note, enqueued_at, now, occurrence_key = state
        if note is None or not note.startswith(_NOTE):
            # An older worker could have invoked a tool and died before writing its note.
            # Guessing by trigger and timestamp can select another firing or invoke twice.
            raise JobFailed(
                "trigger_firing_uncertain",
                "The prior firing has no recovery reference.",
                retry=False,
            )
        firing_id = uuid.UUID(note.removeprefix(_NOTE))
        accepted = await db.get(AgentTriggerRun, firing_id)
        if accepted is not None and accepted.trigger_id == trigger_id:
            return _result(accepted, repeated=True)
        if accepted is not None or firing_id != context.job_id:
            raise JobFailed(
                "trigger_firing_uncertain", "The recorded trigger run is unavailable.", retry=False
            )
        if not force and now - enqueued_at > _LATE:
            # A missed date has no next firing. Leave a subsequently edited or paused
            # schedule alone, including old jobs whose date cannot be identified.
            if occurrence_key is not None:
                await db.execute(
                    update(AgentTrigger)
                    .where(
                        AgentTrigger.id == trigger_id,
                        AgentTrigger.status == "active",
                        AgentTrigger.trigger_type == "one_time",
                        AgentTrigger.schedule_config["scheduled_at"].as_string()
                        == occurrence_key.removeprefix(f"{trigger_id}:"),
                    )
                    .values(status="completed", last_status="skipped", next_run_at=None)
                )
                await db.commit()
            return {"trigger_run_id": None, "status": "skipped", "reason": "late"}
    try:
        run = await execute_trigger(str(trigger_id), force=force, firing_id=firing_id)
    except TriggerRunInFlightError as busy:
        return {"trigger_run_id": str(busy.run_id), "status": "in_flight"}
    except asyncio.CancelledError:
        # The run was stopped (by the user, or this worker is shutting down) and recorded
        # its own end. The job reports it now instead of holding its lease until it
        # expires.
        async with context.session() as db:
            stopped = await db.get(AgentTriggerRun, firing_id)
            return _result(stopped, stopped=True)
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
                first_claim_note=_firing_note,
            )
        )
