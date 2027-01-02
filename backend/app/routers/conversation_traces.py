from __future__ import annotations

import uuid
from collections.abc import AsyncIterator, Sequence
from contextlib import asynccontextmanager
from typing import Annotated

from fastapi import APIRouter, Depends, Query, Response
from pydantic import ValidationError
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.agent_runtime.protocol_egress import project_and_redact_protocol_data
from app.authz.conversation_agent_checks import lent_subagent_ids, require_agent_permission
from app.authz.org_context import OrgContext
from app.authz.policies import PRIVATE, authz_policy
from app.authz.run_decisions import fresh_run_decision_scope
from app.authz.runtime import get_authz
from app.authz.service import AuthzService
from app.dependencies import (
    CurrentUser,
    get_current_user,
    get_db,
    get_org_context,
    owned_conversation,
)
from app.error_codes import (
    trace_not_found,
)
from app.exceptions import ConflictError
from app.models.conversation import INDEPENDENT_JOB_SOURCE, Conversation
from app.models.conversation_run import ConversationRun
from app.models.message_event import MessageEvent
from app.observability.langfuse import is_langfuse_enabled
from app.schemas.conversation import (
    DebugTraceDetailResponse,
    DebugTraceListResponse,
    TraceEvent,
    TurnTraceResponse,
)
from app.schemas.conversation_run_message_links import (
    ConversationRunMessageKey,
    ConversationRunMessageLinkResponse,
)
from app.services import trace_debug_service, trace_storage
from app.services.chat import secrets as chat_secrets
from app.services.conversation_gate_diagnostics import (
    allow_unprojected_history,
    protected_trace_headers,
)
from app.services.conversation_run_message_links import RunMessageLinkQuery, list_run_message_links

router = APIRouter(tags=["conversations"])


async def _require_trace_config(
    db: AsyncSession, conversation: Conversation, context: OrgContext, authz: AuthzService
) -> None:
    """Debug traces expose tool args and prompts: ``agent#can_view_config`` (9.3), also of the
    subagents other people lend to the reader's own agent.

    Legacy keeps owner-only access, so the legacy answer is the owned conversation.
    """
    if conversation.agent_id is None:
        return
    shown = [conversation.agent_id]
    if authz.enforces("agent"):
        shown += await lent_subagent_ids(db, context, conversation.id, conversation.agent_id)
    for agent_id in shown:
        await require_agent_permission(
            context,
            agent_id,
            "can_view_config",
            authz=authz,
            resource_org_id=conversation.org_id,
        )


@asynccontextmanager
async def _debug_history(
    db: AsyncSession, conversation: Conversation, context: OrgContext, authz: AuthzService
) -> AsyncIterator[bool]:
    await _require_trace_config(db, conversation, context, authz)
    async with allow_unprojected_history(db, conversation, context) as allowed:
        yield allowed
        if allowed and conversation.source in {"ui", "draft"} and authz.enforces("agent"):
            with fresh_run_decision_scope(consistency="HIGHER_CONSISTENCY"):
                await _require_trace_config(db, conversation, context, authz)


@router.get(
    "/api/conversations/{conversation_id}/run-message-links",
    response_model=list[ConversationRunMessageLinkResponse],
)
@authz_policy(PRIVATE("conversations", param="conversation_id"))
async def get_conversation_run_message_links(
    conversation_id: uuid.UUID,
    message_id: Annotated[list[ConversationRunMessageKey], Query(min_length=1, max_length=50)],
    db: AsyncSession = Depends(get_db),
    user: CurrentUser = Depends(get_current_user),
    context: OrgContext = Depends(get_org_context),
    conversation: Conversation = Depends(owned_conversation),
) -> list[ConversationRunMessageLinkResponse]:
    return await list_run_message_links(
        db,
        RunMessageLinkQuery(
            conversation_id=conversation_id,
            context=context,
            message_ids=message_id,
            independent_child=conversation.source == INDEPENDENT_JOB_SOURCE,
        ),
    )


def _public_turn_trace(
    record: MessageEvent,
    *,
    secret_values: Sequence[str] | None = None,
) -> TurnTraceResponse:
    """Copy a persisted trace into its browser-safe representation."""
    return TurnTraceResponse(
        assistant_msg_id=record.assistant_msg_id,
        events=project_and_redact_protocol_data(
            "traces",
            record.events or [],
            secret_values=secret_values,
        ),
        last_event_id=record.last_event_id,
        linked_message_ids=record.linked_message_ids,
        created_at=record.created_at,
        completed_at=record.completed_at,
    )


async def _run_status_by_message_event_id(
    db: AsyncSession,
    records: Sequence[MessageEvent],
) -> dict[str, str]:
    run_ids: list[uuid.UUID] = []
    for record in records:
        try:
            run_ids.append(uuid.UUID(str(record.assistant_msg_id)))
        except (TypeError, ValueError):
            continue
    if not run_ids:
        return {}
    rows = await db.execute(
        select(ConversationRun.id, ConversationRun.status).where(ConversationRun.id.in_(run_ids))
    )
    return {str(run_id): status for run_id, status in rows.all()}


@router.get(
    "/api/conversations/{conversation_id}/traces",
    response_model=list[TurnTraceResponse],
)
@authz_policy(PRIVATE("conversations", param="conversation_id"))
async def list_traces(
    conversation_id: uuid.UUID,
    response: Response,
    db: AsyncSession = Depends(get_db),
    user: CurrentUser = Depends(get_current_user),
    context: OrgContext = Depends(get_org_context),
    conversation: Conversation = Depends(owned_conversation),
):
    response.headers["Cache-Control"] = "private, no-store"
    async with allow_unprojected_history(db, conversation, context) as allowed:
        if not allowed:
            return await protected_trace_headers(db, conversation, context)
        return await _read_turn_traces(db, conversation, context)


async def _read_turn_traces(
    db: AsyncSession, conversation: Conversation, context: OrgContext
) -> list[TurnTraceResponse]:
    if conversation.agent_lifecycle_state == "purged":
        from app.services.conversation_history_content import read_purged_history_content

        retained = await read_purged_history_content(db, conversation)
        responses: list[TurnTraceResponse] = []
        for event in retained.events:
            try:
                trace_events = [TraceEvent.model_validate(item) for item in event.events]
            except ValidationError as exc:
                raise ConflictError(
                    "CONVERSATION_HISTORY_INVALID",
                    "Retained trace event does not match the history contract",
                ) from exc
            last_event_id = trace_events[-1].id if trace_events else None
            responses.append(
                TurnTraceResponse(
                    assistant_msg_id=event.assistant_message_id,
                    events=trace_events,
                    last_event_id=last_event_id,
                    linked_message_ids=None,
                    created_at=event.created_at,
                    completed_at=None,
                )
            )
        return responses
    records = await trace_storage.get_readable_conversation_traces(db, conversation, context)
    secrets = tuple(
        await chat_secrets.collect_conversation_secret_values(db, conversation, context)
    )
    return [_public_turn_trace(record, secret_values=secrets) for record in records]


@router.get(
    "/api/conversations/{conversation_id}/debug/traces",
    response_model=DebugTraceListResponse,
)
@authz_policy(PRIVATE("conversations", param="conversation_id"))
async def list_debug_traces(
    conversation_id: uuid.UUID,
    response: Response,
    db: AsyncSession = Depends(get_db),
    user: CurrentUser = Depends(get_current_user),
    context: OrgContext = Depends(get_org_context),
    conversation: Conversation = Depends(owned_conversation),
    authz: AuthzService = Depends(get_authz),
):
    response.headers["Cache-Control"] = "private, no-store"
    async with _debug_history(db, conversation, context, authz) as allowed:
        if not allowed:
            return DebugTraceListResponse(
                conversation_id=conversation_id, langfuse_enabled=is_langfuse_enabled(), traces=[]
            )
        return await _read_debug_traces(db, conversation, context)


async def _read_debug_traces(
    db: AsyncSession, conversation: Conversation, context: OrgContext
) -> DebugTraceListResponse:
    records = await trace_storage.get_readable_conversation_traces(db, conversation, context)
    secrets = tuple(
        await chat_secrets.collect_conversation_secret_values(db, conversation, context)
    )
    run_statuses = await _run_status_by_message_event_id(db, records)
    langfuse_enabled = is_langfuse_enabled()
    fallback_reason = None if langfuse_enabled else "Langfuse disabled"
    return DebugTraceListResponse(
        conversation_id=conversation.id,
        langfuse_enabled=langfuse_enabled,
        fallback_reason=fallback_reason,
        traces=[
            trace_debug_service.summary_from_record(
                record,
                fallback_reason=(fallback_reason if not record.external_trace_id else None),
                run_status=run_statuses.get(record.assistant_msg_id),
                secret_values=secrets,
            )
            for record in records
        ],
    )


@router.get(
    "/api/conversations/{conversation_id}/debug/traces/{trace_id}",
    response_model=DebugTraceDetailResponse,
)
@authz_policy(PRIVATE("conversations", param="conversation_id"))
async def get_debug_trace_detail(
    conversation_id: uuid.UUID,
    trace_id: str,
    response: Response,
    db: AsyncSession = Depends(get_db),
    user: CurrentUser = Depends(get_current_user),
    context: OrgContext = Depends(get_org_context),
    conversation: Conversation = Depends(owned_conversation),
    authz: AuthzService = Depends(get_authz),
):
    response.headers["Cache-Control"] = "private, no-store"
    async with _debug_history(db, conversation, context, authz) as allowed:
        if not allowed:
            raise trace_not_found()
        return await _read_debug_detail(db, conversation, context, trace_id)


async def _read_debug_detail(
    db: AsyncSession, conversation: Conversation, context: OrgContext, trace_id: str
) -> DebugTraceDetailResponse:
    records = await trace_storage.get_readable_conversation_traces(db, conversation, context)
    record = next(
        (item for item in records if trace_id in {item.external_trace_id, item.assistant_msg_id}),
        None,
    )
    if record is None:
        raise trace_not_found()

    run_statuses = await _run_status_by_message_event_id(db, [record])
    secrets = tuple(
        await chat_secrets.collect_conversation_secret_values(db, conversation, context)
    )
    summary, spans, raw, fallback_reason = await trace_debug_service.build_debug_detail(
        record,
        run_status=run_statuses.get(record.assistant_msg_id),
        secret_values=secrets,
    )
    return DebugTraceDetailResponse(
        conversation_id=conversation.id,
        trace=summary,
        spans=spans,
        raw=raw,
        fallback_reason=fallback_reason,
    )
