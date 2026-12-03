"""Stream context, trace, and event persistence extracted from ``conversation_stream_service``."""

from __future__ import annotations

import uuid
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import Any

from sqlalchemy import select

from app.agent_runtime import event_names
from app.agent_runtime.event_broker import registry as broker_registry
from app.agent_runtime.runtime_config import AgentConfig
from app.authz.org_context import OrgContext
from app.config import settings
from app.conversation_gate import JOURNAL_POLICY_VERSION, ROOM_OWNER_GENERATION
from app.database import TenantScoped, tenant_session, tenant_sessions
from app.dependencies import CurrentUser
from app.guardrails.pinning import ADMISSION_METADATA_KEY, admission_policy_for_run
from app.models.conversation import ROOM_SOURCE, Conversation
from app.models.conversation_run import ConversationRun, utc_now_naive
from app.models.room_work_execution import RoomAssignmentRun
from app.observability.langfuse import LangfuseTraceRecord
from app.services import trace_storage
from app.services.artifact_service import (
    ArtifactDeltaRecorder,
    ArtifactRuntimeContext,
    finalize_artifacts_for_run,
    link_artifacts_to_messages,
)
from app.services.conversation_run_fence import (
    RunOwnershipLost,
    current_run_fence,
    lock_current_output,
)
from app.services.conversation_stream_protocol import StreamCtx, stream_attr


def prepare_stream_context(
    conversation_id: uuid.UUID,
    *,
    run_id: str | None = None,
    tenant: TenantScoped,
) -> StreamCtx:
    broker_registry.close_for_conversation(str(conversation_id))
    resolved_run_id = run_id or str(uuid.uuid4())
    broker = broker_registry.get_or_create(resolved_run_id, conversation_id=str(conversation_id))
    persist_cb = build_persist_callback(conversation_id, resolved_run_id, tenant=tenant)
    return StreamCtx(
        run_id=resolved_run_id,
        broker=broker,
        persist_cb=persist_cb,
        trace_sink=[],
        msg_id_sink=[],
        error_sink=[],
        langfuse_sink=[],
        tenant=tenant,
    )


def build_artifact_recorder(
    *,
    conversation_id: uuid.UUID,
    cfg: AgentConfig,
    user: CurrentUser,
    run_id: str,
    output_dir: Path | None = None,
) -> ArtifactDeltaRecorder | None:
    """``output_dir`` overrides the legacy conversation output dir: a prepared lease
    routes ``/conversations/<thread_id>`` to its own run output root (I24 M1)."""
    if not cfg.agent_id or cfg.room_execution is not None:
        return None
    return ArtifactDeltaRecorder(
        session_factory=tenant_sessions(cfg.org_context, maker=stream_attr("async_session")),
        context=ArtifactRuntimeContext(
            conversation_id=conversation_id,
            org_context=cfg.org_context,
            agent_id=uuid.UUID(cfg.agent_id),
            assistant_msg_id=run_id,
            output_dir=(
                output_dir or Path(settings.conversation_output_dir) / str(conversation_id)
            ).resolve(),
            branch_checkpoint_id=cfg.checkpoint_id,
        ),
    )


def build_persist_callback(
    conversation_id: uuid.UUID, run_id: str, *, tenant: TenantScoped
) -> Callable[[list[dict[str, Any]]], Awaitable[None]]:
    # BE-P5(d): run-scoped persisted-event-id 캐시. append_events 는 partial
    # flush 마다 누적 chunk 전체 id 를 재 SELECT 했다(긴 턴에서 O(T²/64)).
    # 첫 flush 에서 DB 시드 후 증분 유지한다. 불변식: 캐시 ⊆ DB — commit
    # 성공분만 반영하고, 실패 시 None 으로 리셋해 재시도 chunk 가 DB 재로드
    # 경로로 dedup 되게 한다 (캐시가 DB 를 앞서면 재시도 이벤트가 유실된다).
    seen_event_ids: set[str] | None = None
    checked_room_owner: tuple[uuid.UUID, int] | None = None

    async def _callback(events_chunk: list[dict[str, Any]]) -> None:
        nonlocal seen_event_ids, checked_room_owner
        if not events_chunk:
            return
        progress_wake = False
        fence = current_run_fence()
        try:
            async with tenant_session(tenant, maker=stream_attr("async_session")) as session:
                run = None
                if fence is not None:
                    # Cancellation and shutdown each have a final, owner-only marker.
                    allow_canceling = all(
                        event.get("event") == event_names.STALE
                        or (
                            event.get("event") == event_names.MESSAGE_END
                            and isinstance(event.get("data"), dict)
                            and event["data"].get("status") == "canceled"
                        )
                        for event in events_chunk
                    )
                    run = await lock_current_output(
                        session,
                        conversation_id=conversation_id,
                        run_id=run_id,
                        allow_canceling=allow_canceling,
                    )
                # Only the currently locked owner may attest the generation of checked native
                # events. Keep this stamp on private storage, outside both wire transports.
                if any(ROOM_OWNER_GENERATION in row for row in events_chunk):
                    events_chunk = [
                        {k: v for k, v in row.items() if k != ROOM_OWNER_GENERATION}
                        for row in events_chunk
                    ]
                admitted = (run.metadata_json or {}).get(ADMISSION_METADATA_KEY) if run else None
                if (
                    fence is not None
                    and run is not None
                    and isinstance(admitted, dict)
                    and admitted.get("surface") == "room_text"
                ):
                    owner = (fence.owner_token, fence.generation)
                    if (
                        owner != checked_room_owner
                        and await session.scalar(
                            select(RoomAssignmentRun.id)
                            .join(
                                Conversation, Conversation.id == RoomAssignmentRun.conversation_id
                            )
                            .where(
                                RoomAssignmentRun.run_id == run.id,
                                RoomAssignmentRun.conversation_id == conversation_id,
                                RoomAssignmentRun.tenant_id == fence.tenant.tenant_id,
                                RoomAssignmentRun.org_id == fence.tenant.org_id,
                                Conversation.source == ROOM_SOURCE,
                            )
                        )
                        is not None
                    ):
                        checked_room_owner = owner
                    policy = admission_policy_for_run(run.metadata_json, fence.tenant.tenant_id)
                    if checked_room_owner == owner and policy is not None:
                        events_chunk = [
                            {**row, ROOM_OWNER_GENERATION: fence.generation}
                            if row.get(JOURNAL_POLICY_VERSION) == policy.version
                            else row
                            for row in events_chunk
                        ]
                        progress_wake = any(
                            row.get("method") == "messages" and ROOM_OWNER_GENERATION in row
                            for row in events_chunk
                        )
                if seen_event_ids is None:
                    seen_event_ids = await trace_storage.load_persisted_event_ids(
                        session, assistant_msg_id=run_id
                    )
                known = seen_event_ids
                trace = await trace_storage.append_events(
                    session,
                    conversation_id=conversation_id,
                    assistant_msg_id=run_id,
                    events_chunk=events_chunk,
                    status="streaming",
                    known_event_ids=known,
                )
                last_id = trace.last_event_id if trace is not None else None
                if isinstance(last_id, str) and last_id:
                    try:
                        run_uuid = uuid.UUID(run_id)
                    except ValueError:
                        run_uuid = None
                    if run_uuid is not None:
                        if run is None:
                            run = await session.get(ConversationRun, run_uuid)
                        if run is not None:
                            run.last_event_id = last_id
                            if run.is_active:
                                run.heartbeat_at = utc_now_naive()
                await session.commit()
        except Exception:
            seen_event_ids = None
            raise
        if progress_wake and fence is not None:
            from app.services.room_progress_dispatcher import notify_room_progress

            notify_room_progress(fence.tenant, fence.run_id, fence.generation)
        # commit 성공 후에만 캐시 갱신 — chunk id 는 known 과의 차집합이
        # 곧 방금 persist 된 id 셋이므로 그대로 합류한다 (idempotent).
        known.update(
            event_id
            for evt in events_chunk
            if isinstance(event_id := evt.get("id"), str) and event_id
        )

    return _callback


async def finalize_trace(
    conversation_id: uuid.UUID,
    run_id: str,
    trace_sink: list[dict[str, Any]],
    msg_id_sink: list[str],
    langfuse_sink: list[LangfuseTraceRecord],
    *,
    success: bool,
    status: trace_storage.TraceStatus | None = None,
    run_status: str | None = None,
    tenant: TenantScoped,
) -> None:
    final_status: trace_storage.TraceStatus = status or ("completed" if success else "failed")
    trace_record = langfuse_sink[0] if langfuse_sink else None
    async with tenant_session(tenant, maker=stream_attr("async_session")) as session:
        owned = await lock_current_output(
            session, conversation_id=conversation_id, run_id=run_id, allow_terminal=True
        )
        if owned is not None and (owned.is_active or owned.status != run_status):
            raise RunOwnershipLost("A committed terminal decision is required to finalize output")
        conversation = await session.get(Conversation, conversation_id)
        if conversation is None:
            return
        finalized = await trace_storage.finalize_turn(
            session,
            assistant_msg_id=run_id,
            status=final_status,
            raw_msg_ids=msg_id_sink,
            conversation_id=conversation_id,
            external_trace_provider=trace_record.provider if trace_record else None,
            external_trace_id=trace_record.trace_id if trace_record else None,
            external_trace_url=trace_record.trace_url if trace_record else None,
        )
        if finalized is None and trace_sink:
            finalized = await trace_storage.record_turn(
                session,
                conversation_id=conversation_id,
                events=trace_sink,
                raw_msg_ids=msg_id_sink,
                status=final_status,
                external_trace_provider=trace_record.provider if trace_record else None,
                external_trace_id=trace_record.trace_id if trace_record else None,
                external_trace_url=trace_record.trace_url if trace_record else None,
            )
        if conversation.source != ROOM_SOURCE:
            artifact_context = OrgContext(
                user_id=conversation.user_id,
                org_id=conversation.org_id,
                tenant_id=conversation.tenant_id,
            )
            if finalized is not None and finalized.linked_message_ids:
                await link_artifacts_to_messages(
                    session,
                    context=artifact_context,
                    conversation_id=conversation_id,
                    assistant_msg_id=run_id,
                    linked_message_ids=[
                        str(message_id) for message_id in finalized.linked_message_ids
                    ],
                )
            if run_status is not None:
                await finalize_artifacts_for_run(
                    session,
                    context=artifact_context,
                    conversation_id=conversation_id,
                    assistant_msg_id=run_id,
                    run_status=run_status,
                )
        await session.commit()
