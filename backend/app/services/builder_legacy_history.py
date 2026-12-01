"""Carry a verified legacy builder pause into the durable conversation journal."""

from __future__ import annotations

from sqlalchemy.ext.asyncio import AsyncSession

from app.agent_runtime.checkpointer import get_checkpointer
from app.agent_runtime.langgraph_lifecycle_events import lifecycle_protocol_event
from app.agent_runtime.protocol_events import stored_protocol_event
from app.authz.builder_scope import builder_checkpointer
from app.authz.org_context import OrgContext
from app.exceptions import ConflictError
from app.models.builder_session import BuilderSession
from app.models.conversation import Conversation
from app.models.conversation_run import ConversationRun
from app.schemas.builder import BuilderStatus
from app.schemas.conversation_scope import ConversationPolicyTarget
from app.services import conversation_run_service, trace_storage
from app.services.ag_ui_pending_checkpoint import PendingCheckpoint, decode_pending_checkpoint
from app.services.agent_execution_owner import OwnedExecutionRequest, accept_owned_execution
from app.services.conversation_runtime_policy import ensure_conversation_runtime_policy
from app.tenancy.checkpoint_audit import CHECKPOINT_TENANT_KEY


async def legacy_builder_pause(
    db: AsyncSession, session: BuilderSession, context: OrgContext
) -> PendingCheckpoint | None:
    if session.id.version == 5 or session.status in (BuilderStatus.COMPLETED, BuilderStatus.FAILED):
        return None
    thread = str(session.id)
    saver = await builder_checkpointer(db, session.id, context.user_id, saver=get_checkpointer)
    saved = await saver.aget_tuple({"configurable": {"thread_id": thread, "checkpoint_ns": ""}})
    if saved is None:
        return None
    coord = saved.config.get("configurable", {})
    channels = saved.checkpoint["channel_values"]
    scope = {
        "session_id": thread,
        "user_id": str(context.user_id),
        "org_id": str(context.org_id),
        "tenant_id": str(context.tenant_id),
    }
    if (
        coord.get("thread_id") == thread
        and coord.get("checkpoint_ns") == ""
        and coord.get("checkpoint_id") == saved.checkpoint.get("id")
        and saved.metadata.get(CHECKPOINT_TENANT_KEY) == scope["tenant_id"]
        and saved.metadata.get("moldy_run_id") is None
        and all(channels.get(key) == value for key, value in scope.items())
    ):
        pending = decode_pending_checkpoint(saved, builder=True)
        if pending and len(pending.interrupts) == 1:
            (slot,) = pending.interrupts
            if pending.native_kinds[slot["id"]] in {"ask_user", "builder"}:
                return pending
    raise ConflictError(
        "BUILDER_LEGACY_PAUSE_UNAVAILABLE",
        "이 빌더 세션에서 대기 중이던 질문을 확인할 수 없어 이어서 진행할 수 없습니다.",
    )


async def record_legacy_builder_pause(
    db: AsyncSession, conversation: Conversation, context: OrgContext, pause: PendingCheckpoint
) -> None:
    if conversation.agent_id is None:
        raise ValueError("A builder conversation must have its runtime agent")
    await ensure_conversation_runtime_policy(db, ConversationPolicyTarget(conversation.id, context))
    accepted = await accept_owned_execution(
        db,
        OwnedExecutionRequest(
            conversation_id=conversation.id,
            root_agent_id=conversation.agent_id,
            context=context,
            source="chat",
            run_source="start",
            input_preview=None,
            run_metadata={"checkpoint_id": pause.checkpoint_id, "legacy_builder_pause": True},
        ),
    )
    run = await db.get_one(ConversationRun, accepted.run_id)
    (slot,) = pause.interrupts
    ident = slot["id"]
    run_id, thread = str(run.id), str(conversation.id)
    await conversation_run_service.transition_run(db, run, "running")
    requested = stored_protocol_event(
        run_id=run_id,
        thread_id=thread,
        seq=1,
        method="input.requested",
        checkpoint_id=pause.checkpoint_id,
        data={
            "interrupt_id": ident,
            "payload": pause.native_prompt_values.get(ident, slot["value"]),
        },
    )
    interrupted = lifecycle_protocol_event(
        run_id=run_id, thread_id=thread, seq=2, event="interrupted"
    )
    await trace_storage.append_events(
        db,
        conversation_id=conversation.id,
        assistant_msg_id=run_id,
        status="completed",
        events_chunk=[dict(requested), dict(interrupted)],
    )
    await conversation_run_service.transition_run(db, run, "interrupted", interrupt_id=ident)
