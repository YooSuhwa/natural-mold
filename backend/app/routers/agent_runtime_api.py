from __future__ import annotations

import asyncio
import logging
import uuid
from collections.abc import AsyncGenerator, AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass
from typing import Any

import anyio
from fastapi import APIRouter, Depends
from fastapi.responses import StreamingResponse
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload
from starlette.types import Send

from app.agent_api import run_jobs, runtime_service
from app.agent_api.dependencies import ApiKeyPrincipal, get_api_key_principal
from app.agent_api.run_reads import get_run_for_public_id, run_response
from app.agent_api.sse_adapter import (
    adapt_internal_stream,
    adapt_internal_stream_to_openai,
    format_openai_data_sse,
)
from app.authz.agent_api_access import (
    bind_agent_api_authz,
    deployable_agent_ids,
    fresh_decision_scope,
)
from app.authz.agent_api_scope import private_deployment_predicate
from app.authz.policies import KEY, PUBLIC, authz_policy
from app.dependencies import get_db
from app.exceptions import AppError
from app.models.agent_api import AgentApiRun, AgentDeployment
from app.schemas.agent_api import (
    AgentRunInput,
    AgentRunRequest,
    AgentRunResponse,
    AgentThreadCreateRequest,
    AgentThreadResponse,
)
from app.services import audit_service
from app.services.connection_publish import publish_for_agent

logger = logging.getLogger(__name__)

router = APIRouter(
    prefix="/v1", tags=["agent-runtime-api"], dependencies=[Depends(bind_agent_api_authz)]
)

_SSE_HEADERS = {
    "Cache-Control": "no-cache",
    "Connection": "keep-alive",
    "X-Accel-Buffering": "no",
}


def _request_metadata_keys(request: AgentRunRequest) -> list[str]:
    return sorted(str(key) for key in (request.metadata or {}))


async def _record_agent_api_run_audit(
    db: AsyncSession,
    *,
    principal: ApiKeyPrincipal,
    deployment: AgentDeployment,
    request: AgentRunRequest,
    run,
    action: str,
    outcome: str,
    reason_code: str | None = None,
    reason_message: str | None = None,
    metadata: dict[str, object] | None = None,
) -> None:
    await audit_service.record_event(
        db,
        actor_type="api_key",
        actor_user_id=principal.user_id,
        actor_api_key_id=principal.key.id,
        actor_label=principal.key.name,
        owner_user_id=principal.user_id,
        action=action,
        target_type="agent_api_run",
        target_id=run.public_id,
        target_name_snapshot=deployment.public_id,
        target_owner_user_id=principal.user_id,
        outcome=outcome,
        reason_code=reason_code,
        reason_message=reason_message,
        run_id=run.public_id,
        metadata={
            "deployment_id": str(deployment.id),
            "agent_id": str(deployment.agent_id),
            "public_id": deployment.public_id,
            "mode": run.mode,
            "conversation_id": str(run.conversation_id),
            "thread_id": str(run.thread_id) if run.thread_id else None,
            "message_count": len(request.input.messages),
            "external_user_present": bool(request.user),
            "request_metadata_keys": _request_metadata_keys(request),
            **(metadata or {}),
        },
    )


async def _record_agent_api_thread_audit(
    db: AsyncSession,
    *,
    principal: ApiKeyPrincipal,
    deployment: AgentDeployment,
    thread,
    request: AgentThreadCreateRequest,
    action: str,
) -> None:
    await audit_service.record_event(
        db,
        actor_type="api_key",
        actor_user_id=principal.user_id,
        actor_api_key_id=principal.key.id,
        actor_label=principal.key.name,
        owner_user_id=principal.user_id,
        action=action,
        target_type="agent_api_thread",
        target_id=thread.public_id,
        target_name_snapshot=deployment.public_id,
        target_owner_user_id=principal.user_id,
        outcome="success",
        metadata={
            "deployment_id": str(deployment.id),
            "agent_id": str(deployment.agent_id),
            "public_id": deployment.public_id,
            "conversation_id": str(thread.conversation_id),
            "external_user_present": bool(request.user),
            "request_metadata_keys": sorted(str(key) for key in (request.metadata or {})),
        },
    )


@asynccontextmanager
async def _published_for_caller(
    db: AsyncSession, principal: ApiKeyPrincipal, agent_id: uuid.UUID
) -> AsyncIterator[None]:
    """Publish a start error's connection requirements for the key's owner (spec 1-2),
    as the web chat does for its viewer: the caller's user and readiness's
    ``can_view_config`` for the agent."""
    try:
        yield
    except AppError as error:
        await publish_for_agent(db, principal.context, agent_id, error)
        raise


async def _mark_wait_run_failed_and_raise(
    db: AsyncSession,
    run,
    exc: Exception,
) -> None:
    if isinstance(exc, AppError):
        await runtime_service.mark_run_failed(
            db,
            run,
            code=exc.code,
            message=exc.message,
        )
        raise exc

    logger.error("agent API run failed run_id=%s", run.id, exc_info=exc)
    await runtime_service.mark_run_failed(
        db,
        run,
        code="AGENT_API_RUN_FAILED",
        message=run_jobs.failure_text(exc),
    )
    raise AppError(
        code="AGENT_API_RUN_FAILED",
        message="Agent run failed",
        status=500,
    ) from exc


async def _mark_stream_run_failed_and_raise(
    db: AsyncSession,
    run,
    exc: Exception,
) -> None:
    if isinstance(exc, AppError):
        await runtime_service.mark_run_failed(
            db,
            run,
            code=exc.code,
            message=exc.message,
        )
        raise exc

    await runtime_service.mark_run_failed(
        db,
        run,
        code="AGENT_API_STREAM_FAILED",
        message=run_jobs.failure_text(exc, "Agent stream failed"),
    )
    raise AppError(
        code="AGENT_API_STREAM_FAILED",
        message="Agent stream failed",
        status=500,
    ) from exc


@router.get("/health")
@authz_policy(PUBLIC)
async def public_health() -> dict[str, str]:
    return {"status": "ok"}


@router.get("/agents")
@authz_policy(KEY())
async def list_public_agents(
    db: AsyncSession = Depends(get_db),
    principal: ApiKeyPrincipal = Depends(get_api_key_principal),
) -> dict[str, list[dict[str, object]]]:
    principal.require_scope("read")
    statement = (
        select(AgentDeployment)
        .where(
            private_deployment_predicate(principal.context),
            AgentDeployment.status == "active",
        )
        .options(selectinload(AgentDeployment.agent))
        .execution_options(populate_existing=True, autoflush=False)
        .order_by(AgentDeployment.created_at.desc())
    )
    if not principal.key.allow_all_deployments:
        statement = statement.where(
            AgentDeployment.id.in_([link.deployment_id for link in principal.key.deployment_links])
        )
    result = await db.execute(statement)
    deployments = list(result.scalars().all())
    deployable = await deployable_agent_ids(principal.context, [d.agent_id for d in deployments])
    deployments = [deployment for deployment in deployments if deployment.agent_id in deployable]

    data: list[dict[str, object]] = []
    for deployment in deployments:
        agent = deployment.agent
        data.append(
            {
                "id": deployment.public_id,
                "agent_id": str(deployment.agent_id),
                "name": agent.name if agent is not None else deployment.public_id,
                "description": agent.description if agent is not None else None,
                "status": deployment.status,
                "capabilities": [
                    scope
                    for scope in ("invoke", "stream", "background")
                    if scope in set(principal.key.scopes or [])
                    and (scope != "stream" or deployment.allow_streaming)
                    and (scope != "background" or deployment.allow_background)
                ],
            }
        )
    return {"data": data}


@router.post("/threads", response_model=AgentThreadResponse, status_code=201)
@authz_policy(KEY())
async def create_thread(
    request: AgentThreadCreateRequest,
    db: AsyncSession = Depends(get_db),
    principal: ApiKeyPrincipal = Depends(get_api_key_principal),
) -> AgentThreadResponse:
    deployment = await runtime_service.resolve_deployment_for_agent_id(
        db,
        principal,
        request.agent_id,
        required_scope="invoke",
    )
    thread = await runtime_service.create_thread(
        db,
        principal=principal,
        deployment=deployment,
        request=request,
    )
    await _record_agent_api_thread_audit(
        db,
        principal=principal,
        deployment=deployment,
        thread=thread,
        request=request,
        action="agent_api.thread_create",
    )
    await db.commit()
    return runtime_service.thread_to_response(thread)


@router.get("/threads/{thread_id}", response_model=AgentThreadResponse)
@authz_policy(KEY())
async def get_thread(
    thread_id: str,
    db: AsyncSession = Depends(get_db),
    principal: ApiKeyPrincipal = Depends(get_api_key_principal),
) -> AgentThreadResponse:
    principal.require_scope("read")
    thread = await runtime_service.get_thread_for_public_id(
        db,
        principal=principal,
        thread_id=thread_id,
    )
    return runtime_service.thread_to_response(thread)


@dataclass(frozen=True, slots=True)
class _WorkerWait:
    principal: ApiKeyPrincipal
    deployment: AgentDeployment
    request: AgentRunRequest
    run: AgentApiRun
    action: str
    native: bool


async def _worker_wait_response(
    db: AsyncSession, wait: _WorkerWait, result: run_jobs.WaitResult, *, thread_id: str | None
) -> AgentRunResponse:
    """Answer a blocking call whose run a worker executed.

    A native call whose wait time is up answers with the run as it stands (still running),
    in the shape of ``GET /runs/{id}``, and the caller reads it later. The compatible
    endpoints have no way to read later: for them an unfinished run is an error, never an
    empty answer.
    """
    run = wait.run
    await db.refresh(run)
    unfinished = run.status in {"pending", "running", "canceling"}
    if not result.failed and not wait.native and run.status != "succeeded":
        result = (
            run_jobs.WaitResult(
                True, "AGENT_API_RUN_TIMEOUT", "Agent run did not finish in time", 504
            )
            if unfinished
            else run_jobs.WaitResult(True, "AGENT_API_RUN_CANCELED", "Agent run was stopped", 409)
        )
    metadata: dict[str, object] | None = None
    if run.status == "waiting":
        metadata = {"awaiting_approval": True}
    elif unfinished:
        metadata = {"still_running": True}
    await _record_agent_api_run_audit(
        db,
        principal=wait.principal,
        deployment=wait.deployment,
        request=wait.request,
        run=run,
        action=wait.action,
        outcome="failure" if result.failed else "success",
        reason_code=result.code if result.failed else None,
        reason_message=result.message if result.failed else None,
        metadata=metadata,
    )
    await db.commit()
    if result.failed:
        error = AppError(
            code=result.code,
            message=result.message,
            status=result.http_status,
            details=result.details,
        )
        raise await publish_for_agent(db, wait.principal.context, wait.deployment.agent_id, error)
    return await run_response(db, run, agent_id=wait.deployment.public_id, thread_id=thread_id)


async def _run_wait_response(
    *,
    request: AgentRunRequest,
    db: AsyncSession,
    principal: ApiKeyPrincipal,
    thread_id: str | None,
    native: bool,
) -> AgentRunResponse:
    """A blocking run. Only the native endpoints (``native``) may answer ``waiting`` for an
    inbox deployment (17.3); the compatible ones have no way to read the outcome later."""
    deployment = await runtime_service.resolve_deployment_for_agent_id(
        db,
        principal,
        request.agent_id,
        required_scope="invoke",
    )
    handed = await run_jobs.handed()
    if thread_id is not None:
        thread = await runtime_service.get_thread_for_public_id(
            db,
            principal=principal,
            thread_id=thread_id,
        )
        if thread.deployment_id != deployment.id:
            raise AppError(
                code="AGENT_API_THREAD_AGENT_MISMATCH",
                message="thread does not belong to this agent",
                status=409,
            )
    else:
        thread = None
    messages = runtime_service.validate_messages(request)
    conversation = (
        thread.conversation
        if thread is not None
        else await runtime_service.create_api_conversation(
            db,
            deployment,
            principal=principal,
            title="API run",
        )
    )
    async with _published_for_caller(db, principal, deployment.agent_id):
        cfg = await runtime_service.build_config_for_run(
            db,
            principal=principal,
            deployment=deployment,
            conversation=conversation,
            external_user=(thread.external_user if thread is not None else None) or request.user,
            required_scope="invoke",
        )
    handoff = None
    if handed:
        handoff = run_jobs.Handoff(db, principal, native=native)
    run = await runtime_service.create_run_row(
        db,
        principal=principal,
        deployment=deployment,
        conversation_id=conversation.id,
        thread_id=thread.id if thread is not None else None,
        mode="wait",
        input_payload={"messages": messages},
        metadata=request.metadata,
        issue_job=handoff.issue if handoff is not None else None,
    )
    if run.conversation_run_id is None or run.conversation_id is None:
        raise RuntimeError("accepted API run is missing durable ownership")
    action = "agent_api.thread_run_wait" if thread is not None else "agent_api.run_wait"
    if handoff is not None and (worker_result := await handoff.result()) is not None:
        return await _worker_wait_response(
            db,
            _WorkerWait(principal, deployment, request, run, action, native),
            worker_result,
            thread_id=thread.public_id if thread is not None else None,
        )
    try:
        if handoff is not None:
            try:
                with fresh_decision_scope():
                    owned_execution = await run_jobs.prepare_accepted_wait(
                        db, principal, run, native=native
                    )
            except AppError:
                await run_jobs.close_unstarted(db, run.conversation_run_id)
                raise
        else:
            owned_execution = runtime_service.ApiOwnedExecution(
                conversation_run_id=run.conversation_run_id,
                conversation_id=run.conversation_id,
                root_agent_id=deployment.agent_id,
                context=principal.context,
                public_run_id=run.public_id,
                config=cfg,
                messages=list((run.input or {})["messages"]),
                api_run_id=run.id,
                approval=runtime_service.approval_mode(deployment, native_wait=native),
            )
        await db.commit()
        await runtime_service.execute_owned_wait(owned_execution)
        await db.refresh(run)
        await _record_agent_api_run_audit(
            db,
            principal=principal,
            deployment=deployment,
            request=request,
            run=run,
            action=action,
            outcome="success",
            metadata={"awaiting_approval": True} if run.status == "waiting" else None,
        )
        await db.commit()
    except Exception as exc:
        await _record_agent_api_run_audit(
            db,
            principal=principal,
            deployment=deployment,
            request=request,
            run=run,
            action=action,
            outcome="failure",
            reason_code=(exc.code if isinstance(exc, AppError) else "AGENT_API_RUN_FAILED"),
            reason_message=run_jobs.failure_text(exc),
        )
        await db.commit()
        if isinstance(exc, AppError):
            await publish_for_agent(db, principal.context, deployment.agent_id, exc)
        await _mark_wait_run_failed_and_raise(db, run, exc)
    return await run_response(
        db,
        run,
        agent_id=deployment.public_id,
        thread_id=thread.public_id if thread is not None else None,
    )


@router.post("/runs/wait", response_model=AgentRunResponse)
@authz_policy(KEY())
async def run_wait(
    request: AgentRunRequest,
    db: AsyncSession = Depends(get_db),
    principal: ApiKeyPrincipal = Depends(get_api_key_principal),
) -> AgentRunResponse:
    return await _run_wait_response(
        request=request, db=db, principal=principal, thread_id=None, native=True
    )


@router.get("/runs/{run_id}", response_model=AgentRunResponse)
@authz_policy(KEY())
async def get_run(
    run_id: str,
    db: AsyncSession = Depends(get_db),
    principal: ApiKeyPrincipal = Depends(get_api_key_principal),
) -> AgentRunResponse:
    run = await get_run_for_public_id(db, principal=principal, run_id=run_id)
    return await run_response(
        db,
        run,
        agent_id=run.deployment_public_id_snapshot,
        thread_id=run.thread.public_id if run.thread is not None else None,
    )


class _AgentStreamResponse(StreamingResponse):
    """An accepted run also needs cleanup if sending the headers or a frame fails."""

    def __init__(
        self, body: AsyncGenerator[str, None], principal: ApiKeyPrincipal, run: AgentApiRun
    ) -> None:
        super().__init__(body, media_type="text/event-stream", headers=_SSE_HEADERS)
        self._body = body
        self._principal = principal
        self._execution_id = run.conversation_run_id

    async def stream_response(self, send: Send) -> None:
        try:
            await super().stream_response(send)
        except BaseException:
            with anyio.CancelScope(shield=True):
                try:
                    await self._body.aclose()
                finally:
                    await run_jobs.stop_stream(self._principal, self._execution_id)
            raise


class _StreamFrames:
    """A streaming call's frames and who records the run's end.

    The request records it when it executes the run. When a worker does, the worker has
    recorded it and the request only reads. A stream that does not end well for its
    caller then stops the run.
    """

    def __init__(
        self,
        db: AsyncSession,
        principal: ApiKeyPrincipal,
        run: AgentApiRun,
        source: run_jobs.StreamSource,
    ) -> None:
        self._db, self._principal, self._run, self._source = db, principal, run, source
        self.frames = source.frames
        self._succeeded = False

    async def succeeded(self) -> None:
        self._succeeded = True
        if not self._source.stored:
            await runtime_service.mark_run_succeeded(self._db, self._run, output={})

    async def failed(self, error: Exception) -> str:
        """Record the failure and return the text the caller may read."""
        text = run_jobs.failure_text(error)
        if not self._source.stored:
            logger.error("agent API stream failed run_id=%s", self._run.id, exc_info=error)
            await runtime_service.mark_run_failed(
                self._db, self._run, code="AGENT_API_STREAM_FAILED", message=text
            )
        return text

    async def close(self) -> None:
        try:
            await self.frames.aclose()
        finally:
            if not self._succeeded:
                await asyncio.shield(
                    run_jobs.stop_stream(self._principal, self._run.conversation_run_id)
                )


@asynccontextmanager
async def _stream_frames(
    db: AsyncSession,
    principal: ApiKeyPrincipal,
    run: AgentApiRun,
    handoff: run_jobs.Handoff | None,
    execution: runtime_service.ApiOwnedExecution | None,
) -> AsyncIterator[_StreamFrames]:
    stream = _StreamFrames(
        db, principal, run, run_jobs.open_stream(handoff, db, principal, run, execution)
    )
    try:
        yield stream
    finally:
        await stream.close()


async def _run_stream_response(
    *,
    request: AgentRunRequest,
    db: AsyncSession,
    principal: ApiKeyPrincipal,
    thread_id: str | None,
) -> StreamingResponse:
    deployment = await runtime_service.resolve_deployment_for_agent_id(
        db,
        principal,
        request.agent_id,
        required_scope="stream",
    )
    handoff = run_jobs.Handoff(db, principal, native=False) if await run_jobs.handed() else None
    messages = runtime_service.validate_messages(request)
    if thread_id is not None:
        thread = await runtime_service.get_thread_for_public_id(
            db,
            principal=principal,
            thread_id=thread_id,
        )
        if thread.deployment_id != deployment.id:
            raise AppError(
                code="AGENT_API_THREAD_AGENT_MISMATCH",
                message="thread does not belong to this agent",
                status=409,
            )
        conversation = thread.conversation
        api_thread_id = thread.id
        public_thread_id = thread.public_id
        external_user = thread.external_user or request.user
    else:
        thread = None
        conversation = await runtime_service.create_api_conversation(
            db,
            deployment,
            principal=principal,
            title="API stream",
        )
        api_thread_id = None
        public_thread_id = None
        external_user = request.user

    async with _published_for_caller(db, principal, deployment.agent_id):
        cfg = await run_jobs.stream_config(
            handoff,
            db,
            principal=principal,
            deployment=deployment,
            conversation=conversation,
            external_user=external_user,
        )

    run = await runtime_service.create_run_row(
        db,
        principal=principal,
        deployment=deployment,
        conversation_id=conversation.id,
        thread_id=api_thread_id,
        mode="stream",
        input_payload={"messages": messages},
        metadata=request.metadata,
        issue_job=handoff.issue if handoff is not None else None,
    )
    if run.conversation_run_id is None or run.conversation_id is None:
        raise RuntimeError("accepted API run is missing durable ownership")
    owned_execution = cfg and runtime_service.ApiOwnedExecution(
        conversation_run_id=run.conversation_run_id,
        conversation_id=run.conversation_id,
        root_agent_id=deployment.agent_id,
        context=principal.context,
        public_run_id=run.public_id,
        config=cfg,
        messages=list((run.input or {})["messages"]),
    )

    await _record_agent_api_run_audit(
        db,
        principal=principal,
        deployment=deployment,
        request=request,
        run=run,
        action=("agent_api.thread_run_stream" if thread_id is not None else "agent_api.run_stream"),
        outcome="success",
        metadata={"accepted": True},
    )
    await db.commit()

    async def generator() -> AsyncGenerator[str, None]:
        from app.agent_runtime.streaming import format_sse

        async with _stream_frames(db, principal, run, handoff, owned_execution) as stream:
            adapted = adapt_internal_stream(
                stream.frames,
                run_id=run.public_id,
                thread_id=public_thread_id,
                agent_id=deployment.public_id,
            )
            try:
                async for chunk in adapted:
                    yield chunk
                await stream.succeeded()
            except Exception as exc:
                text = await stream.failed(exc)
                yield format_sse("error", {"message": text})
            finally:
                await adapted.aclose()

    return _AgentStreamResponse(generator(), principal, run)


async def _run_openai_stream_response(
    *,
    request: AgentRunRequest,
    db: AsyncSession,
    principal: ApiKeyPrincipal,
    model: str,
) -> StreamingResponse:
    deployment = await runtime_service.resolve_deployment_for_agent_id(
        db,
        principal,
        request.agent_id,
        required_scope="stream",
    )
    handoff = run_jobs.Handoff(db, principal, native=False) if await run_jobs.handed() else None
    messages = runtime_service.validate_messages(request)
    conversation = await runtime_service.create_api_conversation(
        db,
        deployment,
        principal=principal,
        title="OpenAI-compatible stream",
    )
    async with _published_for_caller(db, principal, deployment.agent_id):
        cfg = await run_jobs.stream_config(
            handoff,
            db,
            principal=principal,
            deployment=deployment,
            conversation=conversation,
            external_user=request.user,
        )
    run = await runtime_service.create_run_row(
        db,
        principal=principal,
        deployment=deployment,
        conversation_id=conversation.id,
        thread_id=None,
        mode="openai_stream",
        input_payload={"messages": messages},
        metadata=request.metadata,
        issue_job=handoff.issue if handoff is not None else None,
    )
    if run.conversation_run_id is None or run.conversation_id is None:
        raise RuntimeError("accepted API run is missing durable ownership")
    owned_execution = cfg and runtime_service.ApiOwnedExecution(
        conversation_run_id=run.conversation_run_id,
        conversation_id=run.conversation_id,
        root_agent_id=deployment.agent_id,
        context=principal.context,
        public_run_id=run.public_id,
        config=cfg,
        messages=list((run.input or {})["messages"]),
    )

    async def generator() -> AsyncGenerator[str, None]:
        async with _stream_frames(db, principal, run, handoff, owned_execution) as stream:
            adapted = adapt_internal_stream_to_openai(
                stream.frames,
                run_id=run.public_id,
                model=model,
                created_at=run.created_at,
            )
            try:
                async for chunk in adapted:
                    yield chunk
                await stream.succeeded()
            except Exception as exc:
                text = await stream.failed(exc)
                yield format_openai_data_sse({"error": {"message": text}})
                yield format_openai_data_sse("[DONE]")
            finally:
                await adapted.aclose()

    return _AgentStreamResponse(generator(), principal, run)


@router.post("/runs/stream")
@authz_policy(KEY())
async def run_stream(
    request: AgentRunRequest,
    db: AsyncSession = Depends(get_db),
    principal: ApiKeyPrincipal = Depends(get_api_key_principal),
) -> StreamingResponse:
    return await _run_stream_response(
        request=request,
        db=db,
        principal=principal,
        thread_id=None,
    )


@router.post("/threads/{thread_id}/runs/wait", response_model=AgentRunResponse)
@authz_policy(KEY())
async def thread_run_wait(
    thread_id: str,
    request: AgentRunRequest,
    db: AsyncSession = Depends(get_db),
    principal: ApiKeyPrincipal = Depends(get_api_key_principal),
) -> AgentRunResponse:
    return await _run_wait_response(
        request=request, db=db, principal=principal, thread_id=thread_id, native=True
    )


@router.post("/threads/{thread_id}/runs/stream")
@authz_policy(KEY())
async def thread_run_stream(
    thread_id: str,
    request: AgentRunRequest,
    db: AsyncSession = Depends(get_db),
    principal: ApiKeyPrincipal = Depends(get_api_key_principal),
) -> StreamingResponse:
    return await _run_stream_response(
        request=request,
        db=db,
        principal=principal,
        thread_id=thread_id,
    )


@router.post("/agents/{public_id}/chat-messages", response_model=None)
@authz_policy(KEY())
async def dify_chat_messages(
    public_id: str,
    payload: dict[str, Any],
    db: AsyncSession = Depends(get_db),
    principal: ApiKeyPrincipal = Depends(get_api_key_principal),
) -> dict[str, Any] | StreamingResponse:
    query = str(payload.get("query") or "")
    response_mode = str(payload.get("response_mode") or "blocking")
    user = payload.get("user")
    conversation_id = payload.get("conversation_id")
    request = AgentRunRequest(
        agent_id=public_id,
        input=AgentRunInput(messages=[{"role": "user", "content": query}]),
        user=str(user) if user is not None else None,
        metadata=payload.get("inputs") if isinstance(payload.get("inputs"), dict) else None,
    )
    if response_mode == "streaming":
        if conversation_id:
            return await thread_run_stream(
                str(conversation_id),
                request,
                db,
                principal,
            )
        return await run_stream(request, db, principal)

    if conversation_id:
        run = await _run_wait_response(
            request=request,
            db=db,
            principal=principal,
            thread_id=str(conversation_id),
            native=False,
        )
        thread_id = str(conversation_id)
    else:
        thread = await create_thread(
            AgentThreadCreateRequest(
                agent_id=public_id,
                user=str(user) if user is not None else None,
            ),
            db,
            principal,
        )
        run = await _run_wait_response(
            request=request, db=db, principal=principal, thread_id=thread.id, native=False
        )
        thread_id = thread.id
    return {
        "answer": (run.output or {}).get("answer", ""),
        "conversation_id": thread_id,
        "message_id": run.id,
        "usage": {},
    }


@router.post("/workflows/run", response_model=None)
@authz_policy(KEY())
async def dify_workflow_run(
    payload: dict[str, Any],
    db: AsyncSession = Depends(get_db),
    principal: ApiKeyPrincipal = Depends(get_api_key_principal),
) -> dict[str, Any] | StreamingResponse:
    raw_inputs = payload.get("inputs")
    inputs: dict[str, Any] = raw_inputs if isinstance(raw_inputs, dict) else {}
    agent_id = str(inputs.get("agent_id") or payload.get("agent_id") or "")
    query = str(inputs.get("query") or payload.get("query") or "Run workflow")
    request = AgentRunRequest(
        agent_id=agent_id,
        input=AgentRunInput(messages=[{"role": "user", "content": query}]),
        user=str(payload.get("user")) if payload.get("user") is not None else None,
        metadata=inputs,
    )
    if str(payload.get("response_mode") or "blocking") == "streaming":
        return await run_stream(request, db, principal)
    run = await _run_wait_response(
        request=request, db=db, principal=principal, thread_id=None, native=False
    )
    return {
        "workflow_run_id": run.id,
        "task_id": run.id,
        "data": {
            "id": run.id,
            "status": run.status,
            "outputs": run.output or {},
        },
    }


@router.post("/chat/completions", response_model=None)
@authz_policy(KEY())
async def openai_chat_completions(
    payload: dict[str, Any],
    db: AsyncSession = Depends(get_db),
    principal: ApiKeyPrincipal = Depends(get_api_key_principal),
) -> dict[str, Any] | StreamingResponse:
    model = str(payload.get("model") or "")
    raw_messages = payload.get("messages")
    messages: list[dict[str, Any]] = (
        [message for message in raw_messages if isinstance(message, dict)]
        if isinstance(raw_messages, list)
        else []
    )
    request = AgentRunRequest(
        agent_id=model,
        input=AgentRunInput(messages=messages),
        metadata={"compat": "openai"},
    )
    if bool(payload.get("stream")):
        return await _run_openai_stream_response(
            request=request,
            db=db,
            principal=principal,
            model=model,
        )
    run = await _run_wait_response(
        request=request, db=db, principal=principal, thread_id=None, native=False
    )
    answer = (run.output or {}).get("answer", "")
    return {
        "id": run.id,
        "object": "chat.completion",
        "created": int(run.created_at.timestamp()),
        "model": model,
        "choices": [
            {
                "index": 0,
                "message": {"role": "assistant", "content": answer},
                "finish_reason": "stop",
            }
        ],
        "usage": {},
    }
