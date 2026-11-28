"""A blocking Agent API run as an ``agent_api.run`` job.

The request accepts the run (the run row, its execution envelope and this job commit
together), then waits for the job and answers with the run as the worker left it. The
caller's contract does not change: the same run object, the same error codes, the same
``waiting`` answer for an inbox deployment.

The job names the accepted run. The worker reloads the API key, deployment, conversation
and thread from it and builds the configuration through the same authorizing path as the
request did, so a key revoked or a deployment paused in between ends the run.

A run is started at most once. A second claim (the first worker died) starts a run that
never began, and otherwise only reports what it finds: the model and its tools may have
been called. A run that began and was lost is closed by the run's own stale sweep.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import uuid
from dataclasses import dataclass
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.agent_api import runtime_service
from app.agent_api.dependencies import ApiKeyPrincipal, stored_api_key_principal
from app.approvals.api_runs import ApiAwaitingApproval
from app.config import settings
from app.conversation_runs import site
from app.conversation_runs.lifecycle import wait_handed_job
from app.conversation_runs.site import API_JOB
from app.database import async_session, platform_sessions
from app.exceptions import AppError
from app.jobs import registry, service
from app.jobs.context import JobContext
from app.models.agent_api import AgentApiRun, AgentApiThread
from app.models.conversation import Conversation
from app.models.conversation_run import ConversationRun
from app.models.job import Job
from app.services.agent_execution_lifecycle import RuntimeOwnershipConflict
from app.services.conversation_run_state import transition_run

FAILED = "AGENT_API_RUN_FAILED"


@dataclass(frozen=True, slots=True)
class WaitJob:
    """What the worker cannot read back from the accepted run."""

    native: bool  # only the native endpoints may answer ``waiting`` (17.3)
    external_user: str | None  # the caller's end-user id of a run without a thread


async def handed() -> bool:
    """A blocking run accepted now goes to a run worker instead of this process."""
    sessions = platform_sessions("conversation_run.queue", maker=async_session)
    return await site.runs_on_worker(sessions, API_JOB)


async def enqueue_wait(
    db: AsyncSession, principal: ApiKeyPrincipal, run: AgentApiRun, job: WaitJob
) -> Job:
    """Issue the run's job in the transaction that accepts the run. One job per run."""
    return await service.enqueue(
        db,
        principal.context,
        service.EnqueueRequest(
            API_JOB,
            {"api_run_id": str(run.id), "native": job.native, "external_user": job.external_user},
            # The execution run: the stale sweep leaves a run alone while its job can
            # still be taken by a worker (``site.runs_held_by_workers``).
            resource_id=str(run.conversation_run_id),
            idempotency_key=str(run.id),
            # A second claim only finds out what the first one did (module docstring).
            max_attempts=2,
        ),
        actor_id=principal.user_id,
    )


@dataclass(frozen=True, slots=True)
class WaitResult:
    failed: bool
    code: str = FAILED
    message: str = "Agent run failed"
    http_status: int = 500
    details: dict[str, Any] | None = None


class Handoff:
    """One accepted run's job: issued inside the accepting transaction, then waited for."""

    def __init__(self, db: AsyncSession, principal: ApiKeyPrincipal, job: WaitJob) -> None:
        self._db, self._principal, self._wait = db, principal, job
        self._job: Job | None = None

    async def issue(self, run: AgentApiRun) -> None:
        self._job = await enqueue_wait(self._db, self._principal, run, self._wait)

    async def result(self) -> WaitResult | None:
        """The worker's outcome, or "not failed" when the wait time is up first.

        ``None``: no worker that takes these jobs is left and nobody had claimed this one,
        so it was taken back and the request executes the run itself.

        The run is finished when its job is: the worker stores the output before it ends
        the job. A job that ended without the worker's report (its workers died) failed.
        """
        if self._job is None:
            raise RuntimeError("the run's job was not issued")
        job = await wait_handed_job(
            self._db,
            self._job,
            platform=platform_sessions("conversation_run.queue", maker=async_session),
            seconds=settings.agent_api_wait_seconds,
        )
        if job is None:
            return None
        report = job.result or {}
        if job.state in {"failed", "canceled"}:
            return WaitResult(failed=True)
        if report.get("status") != "failed":
            return WaitResult(failed=False)
        details = report.get("details")
        return WaitResult(
            failed=True,
            code=str(report.get("code") or FAILED),
            message=str(report.get("message") or "Agent run failed"),
            http_status=int(report.get("http_status") or 500),
            details=details if isinstance(details, dict) else None,
        )


async def _prepare(
    db: AsyncSession, context: JobContext, run: AgentApiRun
) -> runtime_service.ApiOwnedExecution:
    if run.api_key_id is None or run.deployment_id is None or run.conversation_run_id is None:
        raise AppError(FAILED, "Agent run is no longer available", 409)
    principal = await stored_api_key_principal(db, run.api_key_id, context)
    deployment = (
        await runtime_service.authorize_deployment(db, principal, run.deployment_id)
    ).deployment
    conversation = await db.get(Conversation, run.conversation_id)
    if conversation is None:
        raise AppError("AGENT_API_THREAD_NOT_FOUND", "thread not found", 404)
    thread = await db.get(AgentApiThread, run.thread_id) if run.thread_id else None
    config = await runtime_service.build_config_for_run(
        db,
        principal=principal,
        deployment=deployment,
        conversation=conversation,
        external_user=(thread.external_user if thread is not None else None)
        or context.payload.get("external_user"),
        required_scope="invoke",
    )
    return runtime_service.ApiOwnedExecution(
        conversation_run_id=run.conversation_run_id,
        conversation_id=conversation.id,
        root_agent_id=deployment.agent_id,
        context=principal.context,
        public_run_id=run.public_id,
        config=config,
        messages=list((run.input or {}).get("messages") or []),
        api_run_id=run.id,
        approval=runtime_service.approval_mode(
            deployment, native_wait=bool(context.payload.get("native"))
        ),
    )


async def _status(context: JobContext, run_id: uuid.UUID) -> str:
    async with context.session() as db:
        status = await db.scalar(select(AgentApiRun.status).where(AgentApiRun.id == run_id))
    return status or "missing"


async def _close_unstarted(db: AsyncSession, execution_id: uuid.UUID | None) -> None:
    """End an accepted run that never began (the worker refused or could not prepare it).

    A run that began records its own end. One that is still queued would otherwise stay
    ``pending`` until the stale sweep.
    """
    execution = await db.scalar(
        select(ConversationRun)
        .where(ConversationRun.id == execution_id, ConversationRun.status == "queued")
        .with_for_update()
    )
    if execution is not None:
        await transition_run(
            db,
            execution,
            "failed",
            error_code="api_run_not_started",
            error_message="The accepted run could not be started.",
        )
        await db.commit()


def _failure(error: Exception) -> dict[str, Any]:
    if isinstance(error, AppError):
        report: dict[str, Any] = {
            "status": "failed",
            "code": error.code,
            "message": error.message,
            "http_status": error.status,
        }
        if error.details:
            with contextlib.suppress(TypeError, ValueError):
                report["details"] = json.loads(json.dumps(dict(error.details)))
        return report
    return {"status": "failed", "code": FAILED, "message": "Agent run failed", "http_status": 500}


async def run_wait_job(context: JobContext) -> dict[str, Any]:
    run_id = uuid.UUID(str(context.payload["api_run_id"]))
    async with context.session() as db:
        run = await db.scalar(
            select(AgentApiRun).where(
                AgentApiRun.id == run_id,
                AgentApiRun.user_id == context.actor_id,
                AgentApiRun.tenant_id == context.tenant_id,
                AgentApiRun.mode == "wait",
            )
        )
        if run is None:
            return {"status": "missing"}
        if run.status != "pending":
            # It began under an earlier claim: report it, never start it over.
            return {"status": run.status, "repeated": True}
        execution_id = run.conversation_run_id  # read now: a rollback expires the row
        try:
            execution = await _prepare(db, context, run)
            await db.commit()  # nothing is held open while the agent works
            outcome = await runtime_service.execute_owned_wait(execution)
            if isinstance(outcome, ApiAwaitingApproval):
                await db.refresh(run)  # ``waiting``: the resumed run settles it
            else:
                run = await runtime_service.mark_run_succeeded(db, run, output={"answer": outcome})
        except asyncio.CancelledError:
            # The run was stopped and recorded its own end. The job reports it now instead
            # of holding its lease until it expires.
            return {"status": await asyncio.shield(_status(context, run_id)), "stopped": True}
        except RuntimeOwnershipConflict:
            # Another process executes this run (it took it while this claim prepared).
            return {"status": await _status(context, run_id), "repeated": True}
        except Exception as error:  # noqa: BLE001 - the run records its failure; the job reports it
            await db.rollback()
            failure = _failure(error)
            await _close_unstarted(db, execution_id)
            # The stored message is the error's own text, as the request path stored it.
            message = failure["message"] if isinstance(error, AppError) else str(error)
            await runtime_service.mark_run_failed(db, run, code=failure["code"], message=message)
            return failure
        return {"status": run.status}


def register_jobs() -> None:
    if registry.get(API_JOB) is None:
        registry.register(
            registry.JobType(
                API_JOB,
                run_wait_job,
                lease_seconds=settings.chat_run_job_lease_seconds,
                max_attempts=2,
            )
        )
