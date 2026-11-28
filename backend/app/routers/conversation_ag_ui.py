from __future__ import annotations

import uuid
from collections.abc import AsyncGenerator, Iterable

from fastapi import APIRouter, Depends, Header, Query, Request
from fastapi.responses import StreamingResponse
from sqlalchemy.ext.asyncio import AsyncSession

from app.agent_runtime.ag_ui_adapter import (
    AG_UI_PROTOCOL_HEADER,
    format_ag_ui_sse,
    is_ag_ui_event_id,
    slice_ag_ui_events_after,
    source_event_id_from_ag_ui,
    stale_run_event,
)
from app.agent_runtime.event_broker import EventBroker, broker_for_run_owner
from app.agent_runtime.event_broker import registry as broker_registry
from app.agent_runtime.protocol_egress import project_and_redact_protocol_data
from app.authz.conversation_scope import can_read_conversation_run_id
from app.authz.org_context import OrgContext
from app.authz.policies import PRIVATE, authz_policy
from app.dependencies import (
    CurrentUser,
    get_current_user,
    get_db,
    get_org_context,
    owned_conversation,
)
from app.error_codes import resume_not_found
from app.models.conversation import Conversation
from app.models.conversation_run import RUN_ACTIVE_STATUSES, ConversationRun
from app.models.message_event import MessageEvent
from app.routers.conversation_agent_protocol_attach import while_broker_owner
from app.routers.conversation_runs import (
    _retryable_attach_error,
    _run_is_stale,
    _waits_for_worker,
)
from app.services import conversation_run_service, trace_storage
from app.services.chat import secrets as chat_secrets
from app.services.conversation_audit_service import record_conversation_run_audit
from app.services.conversation_stream_service import sse_response

router = APIRouter(tags=["conversations"])


async def _broker_ag_ui_generator(
    broker: EventBroker,
    after_id: str | None,
    *,
    conversation_id: uuid.UUID,
    run_id: uuid.UUID,
    secret_values: Iterable[str] | None = None,
) -> AsyncGenerator[str, None]:
    source_after_id = source_event_id_from_ag_ui(after_id)
    source_in_buffer = broker.has_event_id(source_after_id)
    exact_ag_ui_after_id = after_id if is_ag_ui_event_id(after_id) and source_in_buffer else None
    gap_detected = bool(after_id) and not source_in_buffer
    broker_after_id = None if exact_ag_ui_after_id or gap_detected else source_after_id
    seen_after = exact_ag_ui_after_id is None

    if gap_detected:
        # after_id 의 source 이벤트가 ring buffer 에서 evict 됨 — Moldy SSE 의
        # broker_gap degrade 와 대칭으로 stale 마커를 먼저 보내고, buffer 에
        # 남아 있는 구간 전체를 replay 한다 (silent gap 방지).
        for ag_ui_event in slice_ag_ui_events_after(
            [
                stale_run_event(
                    str(run_id),
                    reason="broker_gap",
                    last_event_id=broker.last_event_id,
                )
            ],
            None,
            thread_id=str(conversation_id),
            run_id=str(run_id),
        ):
            yield format_ag_ui_sse(ag_ui_event)

    async for evt in broker.subscribe(after_id=broker_after_id):
        for ag_ui_event in slice_ag_ui_events_after(
            [
                {
                    **evt,
                    "data": project_and_redact_protocol_data(
                        str(evt.get("event") or "ag_ui"),
                        evt.get("data") or {},
                        secret_values=secret_values,
                    ),
                }
            ],
            None,
            thread_id=str(conversation_id),
            run_id=str(run_id),
        ):
            if not seen_after:
                if ag_ui_event["id"] == exact_ag_ui_after_id:
                    seen_after = True
                continue
            yield format_ag_ui_sse(ag_ui_event)


async def _replay_ag_ui_generator(
    record: MessageEvent,
    after_id: str | None,
    *,
    conversation_id: uuid.UUID,
    run_id: uuid.UUID,
    secret_values: Iterable[str] | None = None,
) -> AsyncGenerator[str, None]:
    for evt in slice_ag_ui_events_after(
        [
            project_and_redact_protocol_data(
                str(event.get("event") or "ag_ui"),
                event,
                secret_values=secret_values,
            )
            for event in record.events or []
        ],
        after_id,
        thread_id=str(conversation_id),
        run_id=str(run_id),
    ):
        yield format_ag_ui_sse(evt)


async def _stale_ag_ui_generator(run: ConversationRun) -> AsyncGenerator[str, None]:
    for evt in slice_ag_ui_events_after(
        [
            stale_run_event(
                str(run.id),
                reason="run_worker_lost",
                last_event_id=run.last_event_id,
            )
        ],
        None,
        thread_id=str(run.conversation_id),
        run_id=str(run.id),
    ):
        yield format_ag_ui_sse(evt)


def _headers(run_id: str, mode: str) -> dict[str, str]:
    return {
        "X-Run-Id": run_id,
        "X-Resume-Mode": mode,
        "X-Stream-Protocol": AG_UI_PROTOCOL_HEADER,
    }


@router.get(
    "/api/conversations/{conversation_id}/runs/{run_id}/ag-ui-stream",
)
@authz_policy(PRIVATE("conversations", param="conversation_id"))
async def stream_conversation_run_ag_ui(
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
        # Release the stale-decision lock before any live stream waits for this worker.
        await db.commit()
        return sse_response(
            while_broker_owner(
                _broker_ag_ui_generator(
                    broker,
                    after_id,
                    conversation_id=conversation_id,
                    run_id=run_id,
                    secret_values=secrets,
                ),
                broker=broker,
                conversation_id=conversation_id,
                context=context,
            ),
            extra_headers=_headers(run_id_str, "live"),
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
            _stale_ag_ui_generator(run),
            extra_headers=_headers(run_id_str, "stale"),
        )

    record = await trace_storage.get_trace_by_msg_id(db, run_id_str)
    if record is None or record.conversation_id != conversation_id:
        raise resume_not_found()
    return sse_response(
        _replay_ag_ui_generator(
            record,
            after_id,
            conversation_id=conversation_id,
            run_id=run_id,
            secret_values=secrets,
        ),
        extra_headers=_headers(run_id_str, "replay"),
    )
