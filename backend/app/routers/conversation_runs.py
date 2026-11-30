from __future__ import annotations

import uuid
from collections.abc import AsyncGenerator, Iterable
from datetime import timedelta
from typing import Literal

from fastapi import APIRouter, Depends, Header, HTTPException, Query, Request
from fastapi.responses import Response, StreamingResponse
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.agent_runtime import event_names
from app.agent_runtime.event_broker import (
    BrokeredEvent,
    EventBroker,
    broker_for_run_owner,
    slice_events_after,
)
from app.agent_runtime.event_broker import registry as broker_registry
from app.agent_runtime.protocol_egress import project_and_redact_protocol_data
from app.agent_runtime.streaming import format_sse
from app.authz.conversation_scope import can_read_conversation_run_id
from app.authz.org_context import OrgContext
from app.authz.policies import PRIVATE, authz_policy
from app.config import settings
from app.dependencies import (
    CurrentUser,
    get_current_user,
    get_db,
    get_org_context,
    owned_conversation,
    verify_csrf,
)
from app.error_codes import resume_not_found
from app.models.conversation import Conversation
from app.models.conversation_run import RUN_ACTIVE_STATUSES, ConversationRun, utc_now_naive
from app.models.message_event import MessageEvent
from app.routers.conversation_agent_protocol_attach import run_broker_events
from app.routers.conversation_run_cancel import (
    cancel_owned_conversation_run,
    wait_for_run_terminal,
)
from app.schemas.conversation_run import ConversationRunHistoryResponse, ConversationRunResponse
from app.services import conversation_run_service, trace_storage
from app.services.chat import secrets as chat_secrets
from app.services.conversation_audit_service import record_conversation_run_audit
from app.services.conversation_stream_service import sse_response

router = APIRouter(tags=["conversations"])


def _normalize_event_id(raw: object) -> str | None:
    return raw if isinstance(raw, str) and raw else None


async def _broker_run_generator(
    broker: EventBroker,
    after_id: str | None,
    *,
    context: OrgContext,
    conversation_id: uuid.UUID,
    secret_values: Iterable[str] | None = None,
) -> AsyncGenerator[str, None]:
    gap: BrokeredEvent | None = None
    effective_after_id = after_id
    if after_id and not broker.has_event_id(after_id):
        # last_event_id 가 ring buffer 에서 이미 evict 됨 — 이대로 subscribe 하면
        # replay 단계가 통째로 건너뛰어져 silent gap 이 된다. 누락 구간을 stale
        # 마커로 알리고, buffer 에 남아 있는 구간 전체를 replay 한다 (중복 이벤트는
        # 클라이언트 stream guard 가 id 기준으로 dedup).
        gap = {
            "id": "",
            "event": event_names.STALE,
            "data": {
                "reason": "broker_gap",
                "run_id": broker.run_id,
                "last_event_id": broker.last_event_id,
            },
        }
        effective_after_id = None
    async for evt in run_broker_events(
        broker,
        after_id=effective_after_id,
        conversation_id=conversation_id,
        context=context,
        gap=gap,
        resume_cursor=after_id,
    ):
        yield format_sse(
            evt["event"],
            project_and_redact_protocol_data(
                evt["event"], evt["data"], secret_values=secret_values
            ),
            event_id=_normalize_event_id(evt.get("id")),
        )


async def _replay_run_generator(
    record: MessageEvent,
    after_id: str | None,
    *,
    secret_values: Iterable[str] | None = None,
) -> AsyncGenerator[str, None]:
    for evt in slice_events_after(record.events or [], after_id):
        evt_name = evt.get("event")
        if not isinstance(evt_name, str) or not evt_name:
            continue
        yield format_sse(
            evt_name,
            project_and_redact_protocol_data(
                evt_name,
                evt.get("data") or {},
                secret_values=secret_values,
            ),
            event_id=_normalize_event_id(evt.get("id")),
        )


async def _stale_only_generator(run: ConversationRun) -> AsyncGenerator[str, None]:
    yield format_sse(
        event_names.STALE,
        {
            "reason": "run_worker_lost",
            "run_id": str(run.id),
            "last_event_id": run.last_event_id,
        },
    )


def _run_is_stale(run: ConversationRun) -> bool:
    reference = run.heartbeat_at or run.started_at or run.created_at
    return reference <= utc_now_naive() - timedelta(seconds=settings.chat_run_stale_after_seconds)


async def _waits_for_worker(db: AsyncSession, run: ConversationRun) -> bool:
    """An accepted run a worker is responsible for is waiting its turn, not lost."""
    from app.conversation_runs.site import runs_held_by_workers
    from app.services.conversation_run_queue_worker import _session_factory

    if await runs_held_by_workers(db, [run.id], _session_factory()):
        return True
    if run.status != "queued":
        return False
    from app.services.conversation_run_creation_persistence import accepted_worker_delivery

    return bool(
        await db.scalar(
            select(ConversationRun.id).where(
                ConversationRun.id == run.id, accepted_worker_delivery()
            )
        )
    )


def _retryable_attach_error() -> HTTPException:
    return HTTPException(
        status_code=409,
        detail={
            "code": "RUN_ATTACH_RETRY",
            "message": "Run is active but no local stream broker is available yet.",
        },
        headers={"Retry-After": "1"},
    )


@router.get(
    "/api/conversations/{conversation_id}/runs/active",
    response_model=ConversationRunHistoryResponse | None,
    dependencies=[Depends(owned_conversation)],
)
@authz_policy(PRIVATE("conversations", param="conversation_id"))
async def get_active_conversation_run(
    conversation_id: uuid.UUID,
    db: AsyncSession = Depends(get_db),
    user: CurrentUser = Depends(get_current_user),
    context: OrgContext = Depends(get_org_context),
    conversation: Conversation = Depends(owned_conversation),
):
    run = await conversation_run_service.get_active_run(
        db,
        conversation_id=conversation_id,
        context=context,
    )
    if run is None or not await can_read_conversation_run_id(db, conversation, run.id, context):
        return None
    return ConversationRunHistoryResponse.model_validate(run)


@router.get(
    "/api/conversations/{conversation_id}/runs/{run_id}/stream",
    dependencies=[Depends(owned_conversation)],
)
@authz_policy(PRIVATE("conversations", param="conversation_id"))
async def stream_conversation_run(
    conversation_id: uuid.UUID,
    run_id: uuid.UUID,
    request: Request,
    last_event_id: str | None = Query(None),
    last_event_id_header: str | None = Header(None, alias="Last-Event-ID"),
    db: AsyncSession = Depends(get_db),
    user: CurrentUser = Depends(get_current_user),
    context: OrgContext = Depends(get_org_context),
    conversation: Conversation = Depends(owned_conversation),
) -> StreamingResponse:
    after_id = last_event_id or last_event_id_header
    if not await can_read_conversation_run_id(db, conversation, run_id, context):
        raise resume_not_found()
    run = await conversation_run_service.get_run_for_user(
        db,
        conversation_id=conversation_id,
        run_id=run_id,
        context=context,
        for_update=True,
    )
    if run is None:
        raise resume_not_found()

    run_id_str = str(run_id)
    secrets = tuple(
        await chat_secrets.collect_conversation_secret_values(db, conversation, context)
    )
    broker = broker_for_run_owner(broker_registry.get(run_id_str), run.owner_generation)
    if broker is not None and not broker.is_closed and (not run.owner_generation or run.is_active):
        if broker.conversation_id != str(conversation_id):
            raise resume_not_found()
        # The check above locked the run. A queued worker must be able to start, and an
        # enrolled worker must lock it on each flush while this stream remains open.
        await db.commit()
        return sse_response(
            _broker_run_generator(
                broker,
                after_id,
                secret_values=secrets,
                conversation_id=conversation_id,
                context=context,
            ),
            extra_headers={"X-Run-Id": run_id_str, "X-Resume-Mode": "live"},
        )

    if run.status in RUN_ACTIVE_STATUSES:
        if run.owner_generation or not _run_is_stale(run) or await _waits_for_worker(db, run):
            raise _retryable_attach_error()
        await conversation_run_service.transition_run(
            db,
            run,
            "stale",
            error_code="worker_lost",
            error_message="Active run has no local worker and heartbeat is stale.",
        )
        await conversation_run_service.finalize_run_outputs_for_status(db, run, "stale")
        await record_conversation_run_audit(
            db,
            action="conversation.run_stale",
            run=run,
            user=user,
            request=request,
            status="stale",
        )
        await db.commit()
        return sse_response(
            _stale_only_generator(run),
            extra_headers={"X-Run-Id": run_id_str, "X-Resume-Mode": "stale"},
        )

    record = await trace_storage.get_trace_by_msg_id(db, run_id_str)
    if record is None and run.status == "stale":
        return sse_response(
            _stale_only_generator(run),
            extra_headers={"X-Run-Id": run_id_str, "X-Resume-Mode": "stale"},
        )
    if record is None or record.conversation_id != conversation_id:
        raise resume_not_found()
    return sse_response(
        _replay_run_generator(record, after_id, secret_values=secrets),
        extra_headers={"X-Run-Id": run_id_str, "X-Resume-Mode": "replay"},
    )


@router.post(
    "/api/conversations/{conversation_id}/runs/{run_id}/cancel",
    response_model=ConversationRunResponse,
)
@authz_policy(PRIVATE("conversations", param="conversation_id"))
async def cancel_conversation_run(
    conversation_id: uuid.UUID,
    run_id: uuid.UUID,
    request: Request,
    cancel_independent_jobs: bool = Query(False),
    db: AsyncSession = Depends(get_db),
    user: CurrentUser = Depends(get_current_user),
    context: OrgContext = Depends(get_org_context),
    _csrf: None = Depends(verify_csrf),
):
    result = await cancel_owned_conversation_run(
        db=db,
        conversation_id=conversation_id,
        run_id=run_id,
        user=user,
        context=context,
        request=request,
        cancel_independent_jobs=cancel_independent_jobs,
    )
    return ConversationRunResponse.model_validate(result.run)


@router.post("/threads/{thread_id}/runs/{run_id}/cancel")
@authz_policy(PRIVATE("conversations", param="thread_id"))
async def cancel_langgraph_sdk_run(
    thread_id: uuid.UUID,
    run_id: uuid.UUID,
    request: Request,
    wait: bool = Query(False),
    action: Literal["interrupt", "rollback"] = Query("interrupt"),
    db: AsyncSession = Depends(get_db),
    user: CurrentUser = Depends(get_current_user),
    context: OrgContext = Depends(get_org_context),
    _csrf: None = Depends(verify_csrf),
) -> Response:
    result = await cancel_owned_conversation_run(
        db=db,
        conversation_id=thread_id,
        run_id=run_id,
        user=user,
        context=context,
        request=request,
    )
    headers = {"X-LangGraph-Cancel-Action": action}
    if wait:
        await wait_for_run_terminal(db, result.run.id)
        return Response(status_code=204, headers=headers)
    return Response(status_code=202, headers=headers)


@router.get(
    "/api/conversations/{conversation_id}/runs/{run_id}",
    response_model=ConversationRunHistoryResponse,
    dependencies=[Depends(owned_conversation)],
)
@authz_policy(PRIVATE("conversations", param="conversation_id"))
async def get_conversation_run(
    conversation_id: uuid.UUID,
    run_id: uuid.UUID,
    db: AsyncSession = Depends(get_db),
    user: CurrentUser = Depends(get_current_user),
    context: OrgContext = Depends(get_org_context),
    conversation: Conversation = Depends(owned_conversation),
):
    if not await can_read_conversation_run_id(db, conversation, run_id, context):
        raise resume_not_found()
    run = await conversation_run_service.get_run_for_user(
        db,
        conversation_id=conversation_id,
        run_id=run_id,
        context=context,
    )
    if run is None:
        raise resume_not_found()
    return ConversationRunHistoryResponse.model_validate(run)
