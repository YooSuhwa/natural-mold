"""An Agent API run as an ``agent_api.run`` job.

The request accepts the run (the run row, its execution envelope and this job commit
together). A blocking call then waits for the job and answers with the run as the worker
left it. The caller's contract does not change: the same run object, the same error
codes, the same ``waiting`` answer for an inbox deployment.

A streaming call follows the frames the worker stores while it executes and passes them
through the same adapters as before, so the frames, their order and the closing frame are
those of a run executed in the request. The worker stores a marker when it starts, the
frames the adapters use, and an error frame when the run failed or was stopped. A caller
that goes away stops its run. Stored text passes the trace storage's secret masking.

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
from collections.abc import AsyncGenerator
from dataclasses import dataclass, replace
from typing import Any, Final

import anyio
from sqlalchemy import RowMapping, select
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import raiseload

from app.agent_api import runtime_service
from app.agent_api.access import check_stream_grant, require_stream_grant, stream_grant_query
from app.agent_api.dependencies import (
    ApiKeyPrincipal,
    stored_api_key_principal,
)
from app.agent_api.sse_adapter import _parse_internal_sse
from app.agent_runtime.runtime_config import AgentConfig
from app.agent_runtime.stream_dispatch_guard import guard_stream_dispatch
from app.agent_runtime.streaming import format_sse
from app.authz.agent_api_access import fresh_decision_scope
from app.authz.agent_api_scope import api_run_of_key_owner
from app.config import settings
from app.conversation_runs import committed, site
from app.conversation_runs.lifecycle import wait_handed_job
from app.conversation_runs.site import API_JOB
from app.database import async_session, platform_sessions, tenant_session
from app.exceptions import AppError
from app.jobs import registry, service, wake
from app.jobs.context import JobContext
from app.models.agent_api import AgentApiRun, AgentApiThread, AgentDeployment
from app.models.conversation import Conversation
from app.models.conversation_run import ConversationRun
from app.models.job import Job
from app.services import trace_storage
from app.services.agent_execution_lifecycle import RuntimeOwnershipConflict
from app.services.conversation_run_creation_persistence import finalize_run_outputs_for_status
from app.services.conversation_run_state import request_cancel_run, transition_run
from app.services.spend_flush import write_daily_spend
from app.services.spend_writer import SpendEntry, collect_run_spend

FAILED = "AGENT_API_RUN_FAILED"
STREAM_FAILED = "AGENT_API_STREAM_FAILED"
STREAM_MODES: Final = frozenset({"stream", "openai_stream"})
# The frames the stream adapters read; nothing else of the run's events is stored.
_STORED_EVENTS: Final = frozenset(
    {"content_delta", "tool_call_start", "tool_call_result", "interrupt"}
)
_STARTED: Final = "run_started"
_FINISHED: Final = "run_finished"
_ERROR: Final = "error"
# The worker's closing frames: the request's stream ends with one of them.
_CLOSING: Final = frozenset({_FINISHED, _ERROR})
# Stored frames are committed when this many wait, or this long after the first of them.
_FLUSH_EVENTS: Final = 32
_FLUSH_SECONDS: Final = 0.25
_STOPPED: Final = "Agent run was stopped"
# Between two looks at a job nobody has claimed yet.
_CLAIM_UNHEARD: Final = 0.25
_CLAIM_HEARD: Final = 1.0


async def handed() -> bool:
    """A blocking run accepted now goes to a run worker instead of this process."""
    sessions = platform_sessions("conversation_run.queue", maker=async_session)
    return await site.runs_on_worker(sessions, API_JOB)


async def enqueue_wait(
    db: AsyncSession, principal: ApiKeyPrincipal, run: AgentApiRun, *, native: bool
) -> Job:
    """Issue the run's job in the transaction that accepts the run. One job per run."""
    return await service.enqueue(
        db,
        principal.context,
        service.EnqueueRequest(
            API_JOB,
            {"api_run_id": str(run.id), "native": native},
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


async def _authorize_stream(db: AsyncSession, principal: ApiKeyPrincipal, run: AgentApiRun) -> None:
    """Before every batch a reader delivers: the key may still read this stream."""
    if run.deployment_id is None:
        raise AppError("AGENT_DEPLOYMENT_NOT_FOUND", "deployment not found", 404)
    with fresh_decision_scope():
        await require_stream_grant(db, principal, run.deployment_id)


class Handoff:
    """One accepted run's job: issued inside the accepting transaction, then waited for."""

    def __init__(self, db: AsyncSession, principal: ApiKeyPrincipal, *, native: bool) -> None:
        self._db, self._principal, self._native = db, principal, native
        self._job: Job | None = None

    async def issue(self, run: AgentApiRun) -> None:
        self._job = await enqueue_wait(self._db, self._principal, run, native=self._native)

    async def started(self, run: AgentApiRun) -> bool:
        """Whether a worker took the job, for a call that follows the run's stored frames.

        ``False``: no worker that takes these jobs is left and nobody had claimed this
        one, so it was taken back and the request executes the run itself.
        """
        job = self._job
        if job is None:
            raise RuntimeError("the run's job was not issued")
        platform = platform_sessions("conversation_run.queue", maker=async_session)
        # The worker's first stored frame wakes this wait; the timer covers a lost wake.
        with wake.Waiter(wake.job_key(job.id), run.conversation_id) as woken:
            while True:
                # SSE disconnects can cancel every await in the response task. Let this
                # short transaction return its connection (including pool pre-ping).
                with anyio.CancelScope(shield=True):
                    await self._db.refresh(job)
                    if job.state == "queued":
                        await _authorize_stream(self._db, self._principal, run)
                    await self._db.commit()
                    if job.state != "queued":
                        return True
                    if not await site.run_worker_alive(platform, job.type):
                        if await service.withdraw_queued(self._db, job):
                            return False
                        continue
                await woken.wait(wake.poll_seconds(_CLAIM_UNHEARD, _CLAIM_HEARD))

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


async def prepare_accepted_wait(
    db: AsyncSession,
    principal: ApiKeyPrincipal,
    run: AgentApiRun,
    *,
    native: bool,
    principal_is_current: bool = False,
) -> runtime_service.ApiOwnedExecution:
    """Reauthorize accepted work in whichever process takes it after the wait.

    A streaming run (its stored mode) needs the key's ``stream`` scope and, as in the
    request, neither records an answer nor waits for an approval.

    The key and the deployment are authorized once, here, and the configuration is built
    from that decision. ``principal_is_current``: the caller read the key in this
    transaction just now (the worker), so it is not read a second time either.
    """
    streaming = run.mode in STREAM_MODES
    if run.deployment_id is None or run.conversation_run_id is None:
        raise AppError(FAILED, "Agent run is no longer available", 409)
    authorized = await runtime_service.authorize_deployment(
        db, principal, run.deployment_id, current=principal_is_current
    )
    principal, deployment = authorized.principal, authorized.deployment
    if run.conversation_id is None:
        raise AppError("AGENT_API_THREAD_NOT_FOUND", "thread not found", 404)
    external_user = (
        await db.scalar(
            select(AgentApiThread.external_user).where(AgentApiThread.id == run.thread_id)
        )
        if run.thread_id
        else None
    )
    config = await runtime_service.build_config_for_run(
        db,
        principal=principal,
        deployment=deployment,
        conversation=run.conversation_id,
        # A stateless caller's display identifier is not used for execution or authorization.
        external_user=external_user,
        required_scope="stream" if streaming else "invoke",
        authorized=authorized,
    )
    execution = runtime_service.ApiOwnedExecution(
        conversation_run_id=run.conversation_run_id,
        conversation_id=run.conversation_id,
        root_agent_id=deployment.agent_id,
        context=principal.context,
        public_run_id=run.public_id,
        config=config,
        messages=list((run.input or {}).get("messages") or []),
    )
    if streaming:
        return execution
    return replace(
        execution,
        api_run_id=run.id,
        approval=runtime_service.approval_mode(deployment, native_wait=native),
    )


async def _status(context: JobContext, run_id: uuid.UUID) -> str:
    async with context.session() as db:
        status = await db.scalar(select(AgentApiRun.status).where(AgentApiRun.id == run_id))
    return status or "missing"


async def close_unstarted(db: AsyncSession, execution_id: uuid.UUID | None) -> None:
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


class StreamClaimLost(RuntimeError):
    """The stream moved to a later attempt before this writer could publish."""


class _Frames:
    """The frames of a streaming run, stored for the request that follows them.

    Frame IDs carry the job's attempt: a second claim that starts a run the first one
    never began stores its own frames beside the first claim's marker.
    """

    def __init__(self, context: JobContext, conversation_id: uuid.UUID, trace_id: str) -> None:
        self._context, self._conversation_id, self._trace_id = context, conversation_id, trace_id
        self._buffer: list[dict[str, Any]] = []
        self.spend: list[SpendEntry] = []
        self._uncertain_flush = False
        self._count = 0
        self._first_text = True
        self._lock = asyncio.Lock()
        self._timer: asyncio.Task[None] | None = None

    def _event(self, name: str, data: dict[str, Any]) -> dict[str, Any]:
        self._count += 1
        ident = f"{self._trace_id}-{self._context.attempt}-{self._count}"
        return {"id": ident, "event": name, "data": data}

    async def start(self) -> None:
        """The run begins: the request stops waiting for a worker and follows from here."""
        self._buffer.append(self._event(_STARTED, {}))
        await self._flush()

    async def add(self, chunk: str) -> None:
        name, data = _parse_internal_sse(chunk)
        if name not in _STORED_EVENTS:
            return
        self._buffer.append(self._event(name, data))
        if self._first_text and name == "content_delta":
            self._first_text = False
            # Later frames are batched. A remote reader can display the first one immediately.
            with contextlib.suppress(SQLAlchemyError):
                await self._flush()
            if not self._buffer:
                return
        if len(self._buffer) >= _FLUSH_EVENTS:
            await self._flush()
        elif self._timer is None:
            self._timer = asyncio.create_task(self._later())

    async def _later(self) -> None:
        await asyncio.sleep(_FLUSH_SECONDS)
        self._timer = None  # from here on the flush is not cancelled by ``_close``
        with contextlib.suppress(SQLAlchemyError, StreamClaimLost):
            # A failed timed flush keeps its frames: the next flush stores them, and a
            # failure that lasts fails the run there.
            await self._flush()

    async def require_attempt(self, db: AsyncSession) -> None:
        # Serialize each publication with claim transfer. A suspended writer can resume
        # after its job was reclaimed; it must not append even a failure to the old log.
        attempt = await db.scalar(
            select(Job.attempts).where(Job.id == self._context.job_id).with_for_update(read=True)
        )
        if attempt != self._context.attempt:
            raise StreamClaimLost("stream job reclaimed")

    async def _write(
        self, db: AsyncSession, events: list[dict[str, Any]], end: trace_storage.TraceStatus | None
    ) -> None:
        await self.require_attempt(db)
        if events:
            await trace_storage.append_events(
                db,
                conversation_id=self._conversation_id,
                assistant_msg_id=self._trace_id,
                events_chunk=events,
                # IDs are unique within this attempt. After an ambiguous commit
                # the pending prefix may already be durable; check its stored IDs.
                known_event_ids=None if self._uncertain_flush else set(),
            )
        if end is not None:
            if self.spend:
                await write_daily_spend(db, self.spend)
            await trace_storage.finalize_turn(db, assistant_msg_id=self._trace_id, status=end)

    async def _flush(self, end: trace_storage.TraceStatus | None = None) -> None:
        async with self._lock:
            events = list(self._buffer)
            if not events and end is None:
                return
            # Clear only after both the commit and session exit have succeeded.
            # Cancellation or a lost acknowledgement leaves the buffer for retry.
            try:
                async with self._context.session() as db:
                    await self._write(db, events, end)
                    await db.commit()
            except BaseException:
                self._uncertain_flush = True
                raise
            self._uncertain_flush = False
            del self._buffer[: len(events)]

    async def _stop_timer(self) -> None:
        timer, self._timer = self._timer, None
        if timer is not None:
            timer.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await timer

    async def end(self, db: AsyncSession) -> None:
        """Publish the tail and closing frame in the owner's successful terminal transaction."""
        await self._stop_timer()
        async with self._lock:
            # Keep the pending frames if the owner's transaction rolls back. The failure
            # path can then persist them together with the actual error.
            events = [*self._buffer, self._event(_FINISHED, {})]
            await self._write(db, events, "completed")

    async def fail(self, message: str) -> None:
        """The stream's last frame: the request answers with this message."""
        self._buffer.append(self._event(_ERROR, {"message": message}))
        await self._stop_timer()
        await self._flush("failed")


async def _store_stream(execution: runtime_service.ApiOwnedExecution, frames: _Frames) -> None:
    await frames.start()
    stream = runtime_service.stream_owned_run(replace(execution, write_completion=frames.end))
    try:
        async for chunk in stream:
            await frames.add(chunk)
    finally:
        await stream.aclose()


class StreamFailed(RuntimeError):
    """A stored stream ended with an error; its text is what the caller is told."""


async def stored_stream(principal: ApiKeyPrincipal, run: AgentApiRun) -> AsyncGenerator[str, None]:
    """The frames a worker stored for ``run``, as the internal stream the adapters read.

    Every read runs in the key's company and checks the key again. A failed, stopped or
    lost run ends with ``StreamFailed``, as a failing run does in the request.
    """
    if run.conversation_id is None or run.conversation_run_id is None:
        raise RuntimeError("accepted API run is missing durable ownership")
    if run.deployment_id is None:
        raise StreamFailed("Agent API key is invalid")

    async def authorize(row: RowMapping) -> None:
        try:
            with fresh_decision_scope():
                await check_stream_grant(principal, row)
        except AppError as error:
            if error.status in {401, 403, 404} or error.code == "no_organization":
                raise StreamFailed("Agent API key is invalid") from None
            raise

    target = committed.CommittedRun(
        run.conversation_id,
        run.conversation_run_id,
        str(run.conversation_run_id),
        lambda: tenant_session(principal.context, maker=async_session),
        committed.JoinedReadGrant(
            stream_grant_query(principal, run.deployment_id).subquery(), authorize
        ),
        end_events=_CLOSING,
    )
    finished = False
    try:
        async for event in committed.follow(target):
            name, data = event.get("event"), event.get("data") or {}
            if name == _ERROR:
                raise StreamFailed(str(data.get("message") or "Agent run failed"))
            if name == _FINISHED:
                finished = True
            elif name in _STORED_EVENTS:
                yield format_sse(name, data)
    except committed.RunLost:
        raise StreamFailed("Agent run failed") from None
    if not finished:
        raise StreamFailed("Agent run failed")


@dataclass(slots=True)
class StreamSource:
    """Where a streaming call's frames come from."""

    frames: AsyncGenerator[str, None]
    # A worker executes the run and records its end; this request only reads. Known once
    # the first frame has been asked for.
    stored: bool = False


async def stream_config(
    handoff: Handoff | None,
    db: AsyncSession,
    *,
    principal: ApiKeyPrincipal,
    deployment: AgentDeployment,
    conversation: Conversation,
    external_user: str | None,
) -> AgentConfig | None:
    """Validate before opening an HTTP stream. The worker builds its own current config."""
    config = await runtime_service.build_config_for_run(
        db,
        principal=principal,
        deployment=deployment,
        conversation=conversation,
        external_user=external_user,
        required_scope="stream",
    )
    return config if handoff is None else None


def open_stream(
    handoff: Handoff | None,
    db: AsyncSession,
    principal: ApiKeyPrincipal,
    run: AgentApiRun,
    execution: runtime_service.ApiOwnedExecution | None,
) -> StreamSource:
    """The stored frames of a run a worker took, else the run executed in this request.

    Nothing is waited for here: the response's opening frame goes out first, and the
    wait for a worker happens when the first frame of the run is asked for.
    """
    if handoff is None:
        if execution is None:
            raise RuntimeError("a run executed in the request needs its configuration")
        return StreamSource(runtime_service.stream_owned_run(execution))
    source = StreamSource(_no_frames(), stored=True)

    async def frames() -> AsyncGenerator[str, None]:
        if await handoff.started(run):
            stream = stored_stream(principal, run)
        else:
            # Nobody can take the job. The wait outlived the request's authorization.
            source.stored = False
            try:
                with fresh_decision_scope():
                    taken_back = await prepare_accepted_wait(db, principal, run, native=False)
                await db.commit()  # the executor reacquires the authorization locks itself
            except AppError:
                await close_unstarted(db, run.conversation_run_id)
                raise
            stream = runtime_service.stream_owned_run(taken_back)
        try:
            async for frame in stream:
                yield frame
        finally:
            await stream.aclose()

    source.frames = frames()
    return source


async def _no_frames() -> AsyncGenerator[str, None]:
    return
    yield ""  # pragma: no cover - makes this an async generator


async def stop_stream(principal: ApiKeyPrincipal, execution_id: uuid.UUID | None) -> None:
    """The stream did not end well for its caller (it went away, or it may no longer
    read): the run is stopped, not left to finish for nobody. The process that executes
    it observes the request. A run that has already ended is left as it is."""
    async with tenant_session(principal.context, maker=async_session) as db:
        execution = await db.scalar(
            select(ConversationRun)
            .where(ConversationRun.id == execution_id, ConversationRun.is_active.is_(True))
            .with_for_update()
        )
        if execution is not None and execution.status in {"queued", "running"}:
            unowned = execution.status == "queued" and execution.worker_instance_id is None
            await request_cancel_run(db, execution)
            if unowned:
                # The caller can leave after admission but before any executor starts.
                await transition_run(
                    db, execution, "canceled", allow_workerless_cancellation_ack=True
                )
            await db.commit()


async def _finish_lost_stream(db: AsyncSession, run: AgentApiRun) -> None:
    """Stop the previous claim's stream when its replacement finds it already started."""
    physical = await db.get(ConversationRun, run.conversation_run_id, with_for_update=True)
    if physical is not None and physical.is_active and physical.status in {"running", "canceling"}:
        await transition_run(
            db,
            physical,
            "stale",
            error_code="stream_worker_lost",
            error_message="The worker executing the stream lost its lease.",
        )
        await finalize_run_outputs_for_status(db, physical, "stale")
        run.error_code = STREAM_FAILED
        run.error_message = "Agent run failed"
        run.finished_at = physical.completed_at
        await db.commit()
    await db.refresh(run)


async def run_wait_job(context: JobContext) -> dict[str, Any]:
    run_id = uuid.UUID(str(context.payload["api_run_id"]))
    async with context.session() as db:
        run = await db.scalar(
            select(AgentApiRun)
            .where(
                AgentApiRun.id == run_id,
                api_run_of_key_owner(context.actor_id, context.tenant_id),
                AgentApiRun.mode.in_(("wait", *STREAM_MODES)),
            )
            .options(raiseload(AgentApiRun.deployment), raiseload(AgentApiRun.thread))
        )
        if run is None:
            return {"status": "missing"}
        if run.status != "pending":
            # It began under an earlier claim: report it, never start it over.
            if (
                context.attempt > 1
                and run.mode in STREAM_MODES
                and run.status in {"running", "canceling"}
            ):
                await _finish_lost_stream(db, run)
            return {"status": run.status, "repeated": True}
        execution_id = run.conversation_run_id  # read now: a rollback expires the row
        frames = None
        if run.mode in STREAM_MODES and run.conversation_id and execution_id:
            frames = _Frames(context, run.conversation_id, str(execution_id))
        try:
            if run.api_key_id is None:
                raise AppError(FAILED, "Agent run is no longer available", 409)
            principal = await stored_api_key_principal(db, run.api_key_id, context)
            execution = await prepare_accepted_wait(
                db,
                principal,
                run,
                native=bool(context.payload.get("native")),
                principal_is_current=True,
            )
            await db.commit()  # nothing is held open while the agent works
            if frames is None:
                await runtime_service.execute_owned_wait(execution)
                await db.refresh(run)
            else:
                clock = asyncio.get_running_loop().time
                with (
                    guard_stream_dispatch(lambda: context.owns_lease(clock())),
                    collect_run_spend(context.tenant_id, frames.spend),
                ):
                    await _store_stream(execution, frames)
                await db.refresh(run)
                if run.status == "canceled":
                    await frames.fail(_STOPPED)
        except asyncio.CancelledError:
            # The run was stopped and recorded its own end. The job reports it now instead
            # of holding its lease until it expires.
            status = await asyncio.shield(_status(context, run_id))
            if status == "succeeded":
                # Cancellation may interrupt the acknowledgement of a successful commit.
                return {"status": status}
            if frames is not None:
                with contextlib.suppress(StreamClaimLost):
                    await asyncio.shield(frames.fail(_STOPPED))
            return {"status": status, "stopped": True}
        except (RuntimeOwnershipConflict, StreamClaimLost):
            # Another process executes this run (it took it while this claim prepared).
            return {"status": await _status(context, run_id), "repeated": True}
        except Exception as error:  # noqa: BLE001 - the run records its failure; the job reports it
            await db.rollback()
            if frames is not None:
                try:
                    await frames.require_attempt(db)
                except StreamClaimLost:
                    return {"status": await _status(context, run_id), "repeated": True}
                await db.refresh(run)
                if run.status == "succeeded":
                    # The completion may have committed even if its acknowledgement was lost.
                    return {"status": run.status}
            failure = _failure(error)
            await close_unstarted(db, execution_id)
            # The stored message is the error's own text, as the request path stored it.
            message = failure["message"] if isinstance(error, AppError) else str(error)
            if frames is None:
                await runtime_service.mark_run_failed(
                    db, run, code=failure["code"], message=message
                )
            else:
                # The request used to answer with the error's own text. A storage error
                # of this handler is not the run's error and is not shown.
                text = "Agent run failed" if isinstance(error, SQLAlchemyError) else str(error)
                await runtime_service.mark_run_failed(db, run, code=STREAM_FAILED, message=text)
                await frames.fail(text)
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
