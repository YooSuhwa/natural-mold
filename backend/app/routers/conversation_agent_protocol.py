from __future__ import annotations

import uuid
from collections.abc import AsyncIterator, Collection

from fastapi import APIRouter, Depends, Header, Query, Request
from fastapi.responses import JSONResponse, Response
from sqlalchemy.ext.asyncio import AsyncSession

from app.authz.conversation_agent_checks import bind_request_authz
from app.authz.org_context import OrgContext
from app.authz.policies import PRIVATE, authz_policy
from app.authz.service import AuthzService
from app.database import close_session_shielded
from app.dependencies import CurrentUser, get_current_user, get_db, get_org_context, verify_csrf
from app.routers import conversation_agent_protocol_state as state_api
from app.routers.conversation_agent_protocol_attach import (
    live_broker_for_run,
    wait_for_live_broker_or_terminal,
    while_broker_owner,
)
from app.routers.conversation_agent_protocol_commands import handle_thread_command
from app.routers.conversation_agent_protocol_contracts import (
    AgentCommandRequest,
    HistoryRequest,
    SubscribeRequest,
    UpdateStateRequest,
    protocol_headers,
    state_response,
)
from app.routers.conversation_agent_protocol_interrupts import (
    interrupts_from_tasks,
    load_pending_interrupt_tasks,
)
from app.routers.conversation_agent_protocol_replay import (
    load_protocol_events,
    protocol_replay_generator,
)
from app.routers.conversation_agent_protocol_runtime import (
    get_owned_thread,
    protocol_broker_generator,
)
from app.routers.conversation_agent_protocol_stale import maybe_mark_stale_active_run
from app.routers.conversation_agent_protocol_state_snapshot import (
    collect_state_secret_values,
    load_thread_state_snapshot,
)
from app.routers.conversation_agent_protocol_thread_stream import (
    needs_thread_stream,
    protocol_thread_stream_generator,
    until_view_revoked,
)
from app.schemas.conversation_history_protocol import RunMetadata, ThreadStateResponse
from app.services import conversation_run_service
from app.services.conversation_run_worker import start_conversation_run
from app.services.conversation_stream_service import sse_response
from app.services.partial_model_output import (
    PARTIAL_OUTPUT_KEY,
    PARTIAL_STREAM_ERROR,
    read_partial_output,
)

router = APIRouter(tags=["conversations"])

ACTIVE_THREAD_NEXT = "__moldy_active_run__"


def _run_metadata(run: object | None) -> RunMetadata | None:
    if run is None:
        return None
    run_id = getattr(run, "id", None)
    status = getattr(run, "status", None)
    if run_id is None or not isinstance(status, str):
        return None
    metadata = RunMetadata(id=str(run_id), status=status)
    if status == "failed":
        error_code = getattr(run, "error_code", None)
        if isinstance(error_code, str) and error_code:
            metadata["error_code"] = error_code
        # error_message는 stream_error(모델/provider 실패)일 때만 채팅 에러 버블에
        # 노출한다. 이 값은 worker가 public_stream_error_message(블록리스트) + run
        # credential 값 기반 마스킹을 거친다(_redact_run_error_message). runtime_error
        # (스트림 바깥 인프라 예외)는 파일경로/DB호스트 등 내부 토폴로지가 섞일 수
        # 있고 위 2단 마스킹으로도 안 가려지므로, 채팅 UI엔 프론트 폴백 문구만 보이게
        # 하고 마스킹된 상세는 저장값(GET /runs/{id}, 운영/디버그)에만 둔다.
        # stale/canceled의 내부 사유도 프론트가 자체 문구로 표시하므로 노출하지 않는다.
        error_message = getattr(run, "error_message", None)
        if error_code == "stream_error" and isinstance(error_message, str) and error_message:
            metadata["error_message"] = error_message
    return metadata


def _latest_run_metadata(
    run: object | None, checkpoint_run_id: str | None, secrets: Collection[str]
) -> RunMetadata | None:
    result = _run_metadata(run)
    if (
        result is not None
        and result.get("error_code") == PARTIAL_STREAM_ERROR
        and result["id"] == checkpoint_run_id
    ):
        metadata = getattr(run, "metadata_json", None)
        if isinstance(metadata, dict):
            projected = read_partial_output(metadata.get(PARTIAL_OUTPUT_KEY), secrets)
            if projected is not None:
                result["partial_output"] = projected
    return result


def _active_thread_next_nodes(run: object | None) -> list[str]:
    status = getattr(run, "status", None)
    return [ACTIVE_THREAD_NEXT] if status in {"queued", "running", "canceling"} else []


@router.post("/api/conversations/{conversation_id}/langgraph/threads/{thread_id}/commands")
@authz_policy(PRIVATE("conversations", param="conversation_id"))
async def post_thread_command(
    conversation_id: uuid.UUID,
    thread_id: str,
    command: AgentCommandRequest,
    request: Request,
    db: AsyncSession = Depends(get_db),
    user: CurrentUser = Depends(get_current_user),
    context: OrgContext = Depends(get_org_context),
    _csrf: None = Depends(verify_csrf),
    _authz: AuthzService = Depends(bind_request_authz),
) -> JSONResponse:
    conversation = await get_owned_thread(
        db,
        conversation_id=conversation_id,
        thread_id=thread_id,
        context=context,
    )
    return await handle_thread_command(
        context=context,
        conversation=conversation,
        command=command,
        request=request,
        db=db,
        user=user,
        start_run=start_conversation_run,
    )


@router.get("/api/conversations/{conversation_id}/langgraph/threads/{thread_id}/state")
@authz_policy(PRIVATE("conversations", param="conversation_id"))
async def get_thread_state(
    conversation_id: uuid.UUID,
    thread_id: str,
    request: Request,
    read_only: bool = False,
    db: AsyncSession = Depends(get_db),
    user: CurrentUser = Depends(get_current_user),
    context: OrgContext = Depends(get_org_context),
) -> ThreadStateResponse:
    conversation = await get_owned_thread(
        db,
        conversation_id=conversation_id,
        thread_id=thread_id,
        context=context,
    )
    readable_run_ids = await conversation_run_service.readable_conversation_run_ids(
        db, conversation, context
    )
    if conversation.agent_lifecycle_state == "purged":
        snapshot = await load_thread_state_snapshot(conversation, context, db=db, secret_values=())
        latest_run = await conversation_run_service.latest_run_for_conversation(
            db,
            conversation_id=conversation.id,
            context=context,
            readable_run_ids=readable_run_ids,
        )
        latest_metadata = _run_metadata(latest_run)
        values = dict(snapshot.values)
        if latest_metadata is not None:
            values["__moldy_runtime"] = {"latest_run": latest_metadata}
        checkpoint_id = conversation.active_branch_checkpoint_id
        return {
            "values": values,
            "next": [],
            "tasks": [],
            "checkpoint": (
                {
                    "thread_id": str(conversation.id),
                    "checkpoint_id": checkpoint_id,
                    "checkpoint_ns": "",
                }
                if checkpoint_id
                else None
            ),
            "metadata": {
                "conversation_id": str(conversation.id),
                "agent_id": None,
                "source": "retained_history_manifest",
                "checkpoint_by_message_id": snapshot.checkpoint_by_message_id,
                "parent_checkpoint_by_message_id": snapshot.parent_checkpoint_by_message_id,
                "latest_run": latest_metadata,
            },
            "created_at": conversation.updated_at.isoformat(),
            "parent_checkpoint": None,
        }
    tasks = await load_pending_interrupt_tasks(db, conversation, user_id=user.id, context=context)
    secrets = await collect_state_secret_values(db, conversation, context)
    snapshot = await load_thread_state_snapshot(conversation, context, db=db, secret_values=secrets)
    current_run = await conversation_run_service.current_run_for_conversation(
        db,
        conversation_id=conversation.id,
        context=context,
        readable_run_ids=readable_run_ids,
    )
    latest_run = await conversation_run_service.latest_run_for_conversation(
        db,
        conversation_id=conversation.id,
        context=context,
        readable_run_ids=readable_run_ids,
    )
    if not read_only and current_run is not None and current_run.is_active:
        stale = await maybe_mark_stale_active_run(
            db,
            run_id=current_run.id,
            conversation=conversation,
            user=user,
            request=request,
            context=context,
        )
        if stale is not None:
            current_run = None
            latest_run = stale.run
    return state_response(
        conversation,
        values=snapshot.values,
        tasks=tasks,
        next_nodes=_active_thread_next_nodes(current_run),
        checkpoint_by_message_id=snapshot.checkpoint_by_message_id,
        parent_checkpoint_by_message_id=snapshot.parent_checkpoint_by_message_id,
        active_run=_run_metadata(current_run),
        latest_run=_latest_run_metadata(latest_run, snapshot.checkpoint_run_id, secrets),
    )


@router.post("/api/conversations/{conversation_id}/langgraph/threads/{thread_id}/state")
@authz_policy(PRIVATE("conversations", param="conversation_id"))
async def update_thread_state(
    conversation_id: uuid.UUID,
    thread_id: str,
    request: UpdateStateRequest,
    db: AsyncSession = Depends(get_db),
    user: CurrentUser = Depends(get_current_user),
    context: OrgContext = Depends(get_org_context),
    _csrf: None = Depends(verify_csrf),
) -> ThreadStateResponse:
    conversation = await get_owned_thread(
        db,
        conversation_id=conversation_id,
        thread_id=thread_id,
        context=context,
    )
    return await state_api.update_thread_state_response(
        db,
        conversation=conversation,
        request=request,
        user=user,
        context=context,
    )


@router.post("/api/conversations/{conversation_id}/langgraph/threads/{thread_id}/history")
@authz_policy(PRIVATE("conversations", param="conversation_id"))
async def get_thread_history(
    conversation_id: uuid.UUID,
    thread_id: str,
    request: HistoryRequest,
    db: AsyncSession = Depends(get_db),
    user: CurrentUser = Depends(get_current_user),
    context: OrgContext = Depends(get_org_context),
    _csrf: None = Depends(verify_csrf),
) -> list[ThreadStateResponse]:
    conversation = await get_owned_thread(
        db,
        conversation_id=conversation_id,
        thread_id=thread_id,
        context=context,
    )
    return await state_api.load_thread_history_response(
        conversation, request, db=db, user=user, context=context
    )


async def _subscription_db(db: AsyncSession = Depends(get_db)) -> AsyncIterator[AsyncSession]:
    # Authentication and the initial thread read share the request session. Release it
    # before SSE starts. Replay and ownership checks each open a fresh scoped session.
    try:
        yield db
    finally:
        await close_session_shielded(db)


@router.post("/api/conversations/{conversation_id}/langgraph/threads/{thread_id}/stream/events")
@authz_policy(PRIVATE("conversations", param="conversation_id"))
async def subscribe_thread_events(
    conversation_id: uuid.UUID,
    thread_id: str,
    request: SubscribeRequest,
    http_request: Request,
    last_event_id: str | None = Query(None),
    last_event_id_header: str | None = Header(None, alias="Last-Event-ID"),
    db: AsyncSession = Depends(_subscription_db, scope="function"),
    user: CurrentUser = Depends(get_current_user),
    context: OrgContext = Depends(get_org_context),
    _csrf: None = Depends(verify_csrf),
) -> Response:
    conversation = await get_owned_thread(
        db,
        conversation_id=conversation_id,
        thread_id=thread_id,
        context=context,
    )
    after_id = last_event_id or last_event_id_header
    params = request.as_params()
    if needs_thread_stream(params):
        stream = protocol_thread_stream_generator(
            context=context,
            conversation_id=conversation.id,
            thread_id=str(conversation.id),
            params=params,
            after_id=after_id,
            is_disconnected=http_request.is_disconnected,
        )
        return sse_response(
            until_view_revoked(stream), extra_headers=protocol_headers(mode="thread")
        )

    readable_run_ids = await conversation_run_service.readable_conversation_run_ids(
        db, conversation, context
    )
    current_run = await conversation_run_service.current_run_for_conversation(
        db,
        conversation_id=conversation.id,
        context=context,
        readable_run_ids=readable_run_ids,
    )
    if current_run is not None and current_run.is_active:
        broker = live_broker_for_run(current_run)
        if broker is None:
            current_run = await wait_for_live_broker_or_terminal(db, current_run.id)
            broker = live_broker_for_run(current_run)
        if current_run is None or not current_run.is_active:
            events = await load_protocol_events(db, conversation.id, context=context)
            return sse_response(
                protocol_replay_generator(
                    events,
                    params,
                    after_id=after_id,
                ),
                extra_headers=protocol_headers(mode="replay"),
            )
        if broker is not None:
            stream = protocol_broker_generator(
                broker, thread_id=str(conversation.id), params=params, after_id=after_id
            )
            return sse_response(
                while_broker_owner(
                    stream,
                    broker=broker,
                    conversation_id=conversation.id,
                    context=context,
                    authorize_publications=True,
                ),
                extra_headers=protocol_headers(mode="live", run_id=str(current_run.id)),
            )
        stale = await maybe_mark_stale_active_run(
            db,
            run_id=current_run.id,
            conversation=conversation,
            user=user,
            request=http_request,
            context=context,
        )
        if stale is not None:
            return sse_response(
                protocol_replay_generator(
                    stale.events,
                    params,
                    after_id=after_id,
                    final_events=[stale.stale_event],
                ),
                extra_headers=protocol_headers(mode="stale", run_id=str(stale.run.id)),
            )
        return JSONResponse(
            {
                "error": "RUN_ATTACH_RETRY",
                "message": "Run is active but its live event stream is not attached yet.",
                "run_id": str(current_run.id),
                "last_event_id": current_run.last_event_id,
            },
            status_code=409,
            headers=protocol_headers(run_id=str(current_run.id)),
        )

    events = await load_protocol_events(db, conversation.id, context=context)
    return sse_response(
        protocol_replay_generator(
            events,
            params,
            after_id=after_id,
        ),
        extra_headers=protocol_headers(mode="replay"),
    )


@router.get("/api/conversations/{conversation_id}/langgraph/state")
@authz_policy(PRIVATE("conversations", param="conversation_id"))
async def get_compat_thread_state(
    conversation_id: uuid.UUID,
    request: Request,
    read_only: bool = False,
    db: AsyncSession = Depends(get_db),
    user: CurrentUser = Depends(get_current_user),
    context: OrgContext = Depends(get_org_context),
) -> dict[str, object]:
    conversation = await get_owned_thread(
        db,
        conversation_id=conversation_id,
        thread_id=str(conversation_id),
        context=context,
    )
    tasks = await load_pending_interrupt_tasks(db, conversation, user_id=user.id, context=context)
    secrets = await collect_state_secret_values(db, conversation, context)
    snapshot = await load_thread_state_snapshot(conversation, context, db=db, secret_values=secrets)
    readable_run_ids = await conversation_run_service.readable_conversation_run_ids(
        db, conversation, context
    )
    current_run = await conversation_run_service.current_run_for_conversation(
        db,
        conversation_id=conversation.id,
        context=context,
        readable_run_ids=readable_run_ids,
    )
    latest_run = await conversation_run_service.latest_run_for_conversation(
        db,
        conversation_id=conversation.id,
        context=context,
        readable_run_ids=readable_run_ids,
    )
    if not read_only and current_run is not None and current_run.is_active:
        stale = await maybe_mark_stale_active_run(
            db,
            run_id=current_run.id,
            conversation=conversation,
            user=user,
            request=request,
            context=context,
        )
        if stale is not None:
            current_run = None
            latest_run = stale.run
    state = state_response(
        conversation,
        values=snapshot.values,
        tasks=tasks,
        next_nodes=_active_thread_next_nodes(current_run),
        checkpoint_by_message_id=snapshot.checkpoint_by_message_id,
        parent_checkpoint_by_message_id=snapshot.parent_checkpoint_by_message_id,
        active_run=_run_metadata(current_run),
        latest_run=_latest_run_metadata(latest_run, snapshot.checkpoint_run_id, secrets),
    )
    return {
        "thread_id": str(conversation.id),
        "values": state["values"],
        "messages": state["values"]["messages"],
        "interrupts": interrupts_from_tasks(tasks),
        "checkpoint_by_message_id": snapshot.checkpoint_by_message_id,
        "parent_checkpoint_by_message_id": snapshot.parent_checkpoint_by_message_id,
        "active_run": _run_metadata(current_run),
        "latest_run": state["metadata"].get("latest_run"),
    }
