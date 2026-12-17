"""Run event publication, audit, and post-terminal effects (Task 10 I4 worker split)."""

from __future__ import annotations

import json
import logging
import uuid
from collections.abc import Collection
from typing import Any, Literal

from sqlalchemy import or_, select

from app.agent_runtime import event_names
from app.agent_runtime.chat_steer_model_delivery import steer_message_id
from app.agent_runtime.event_broker import BrokeredEvent, EventBroker
from app.agent_runtime.memory_paths import origin_run
from app.agent_runtime.protocol_redaction import REDACTED_SENSITIVE_FIELD
from app.authz.conversation_scope import require_private_conversation
from app.authz.worker_conversation_scope import (
    WorkerConversationTarget,
    load_worker_conversation,
)
from app.database import TenantScoped
from app.dependencies import CurrentUser
from app.guardrails.conversation_copies import REFUSED_INPUT_PREVIEW
from app.guardrails.detectors import mask_secret_spans
from app.marketplace.redaction import replace_secret_values
from app.models.conversation_run import ConversationRun
from app.models.conversation_run_input import ConversationRunInput
from app.models.conversation_run_steer import ConversationRunSteer
from app.models.organization import Tenant
from app.services import conversation_run_service, thread_branch_service
from app.services import conversation_stream_service as stream_service
from app.services.conversation_audit_service import record_conversation_run_audit
from app.services.conversation_run_fence import (
    RunOwnershipLost,
    current_run_fence,
    lock_current_output,
)
from app.services.conversation_run_queue_payload import refused_payload, refused_text_digest
from app.services.conversation_run_task_registry import (
    _tenant_session,
    worker_attr,
)
from app.services.conversation_run_terminal_delivery import OwnerTerminalDelivery
from app.services.conversation_stream_service import StreamCtx

logger = logging.getLogger("app.services.conversation_run_worker")


def _parse_sse_chunk(chunk: str) -> list[tuple[str, str | None, dict[str, Any]]]:
    events: list[tuple[str, str | None, dict[str, Any]]] = []
    for block in chunk.split("\n\n"):
        event_name: str | None = None
        event_id: str | None = None
        data_lines: list[str] = []
        for raw_line in block.splitlines():
            if raw_line.startswith("event:"):
                event_name = raw_line[len("event:") :].strip()
            elif raw_line.startswith("id:"):
                event_id = raw_line[len("id:") :].strip()
            elif raw_line.startswith("data:"):
                data_lines.append(raw_line[len("data:") :].strip())
        if not event_name:
            continue
        raw_data = "\n".join(data_lines).strip()
        try:
            data = json.loads(raw_data) if raw_data else {}
        except json.JSONDecodeError:
            data = {"raw": raw_data}
        if isinstance(data, dict):
            events.append((event_name, event_id or None, data))
    return events


def _publish_yielded_chunk_if_needed(
    ctx: StreamCtx,
    chunk: str,
    compat_seq: int,
    emitted_events: list[dict[str, Any]] | None = None,
    *,
    broker: EventBroker | OwnerTerminalDelivery | None = None,
) -> int:
    target_broker = broker or ctx.broker
    for event_name, event_id, data in _parse_sse_chunk(chunk):
        if event_id:
            resolved_id = event_id
        else:
            compat_seq += 1
            resolved_id = f"{ctx.run_id}-compat-{compat_seq}"
        if target_broker.last_event_id == resolved_id:
            continue
        event: BrokeredEvent = {"id": resolved_id, "event": event_name, "data": data}
        target_broker.publish_nowait(event)
        if emitted_events is not None:
            emitted_events.append(dict(event))
    return compat_seq


def _redact_run_error_message(text: str, secret_values: set[str]) -> str | None:
    """실패 런의 error_message를 값 기반 마스킹 후 저장용으로 정리한다.

    run에 주입된 credential 값이 예외 텍스트에 echo되는 케이스를 exact-substring
    치환으로 가린다(ADR-021). run-secret ContextVar는
    스트림 종료 시 이미 reset되므로 cfg.secret_values를 명시적으로 넘긴다.
    """
    masked = replace_secret_values(
        text, secret_values, placeholder=REDACTED_SENSITIVE_FIELD
    ).strip()[:1000]
    return masked or None


async def _publish_owner_events(ctx: StreamCtx, events: list[BrokeredEvent]) -> None:
    stored = [dict(event) for event in events]
    fenced = current_run_fence() is not None
    if fenced:
        await ctx.persist_cb(stored)
    for event in events:
        ctx.broker.publish_nowait(event)
    if not fenced:
        await ctx.persist_cb(stored)
    ctx.trace_sink.extend(stored)


async def _publish_error(ctx: StreamCtx, message: str) -> None:
    events: list[BrokeredEvent] = []
    for chunk in stream_service.error_sse_pair(message):
        for event_name, event_id, data in _parse_sse_chunk(chunk):
            events.append(
                {
                    "id": event_id or f"{ctx.run_id}-compat-{len(events) + 1}",
                    "event": event_name,
                    "data": data,
                }
            )
    if events:
        await _publish_owner_events(ctx, events)


async def _publish_message_end(ctx: StreamCtx, *, status: str) -> None:
    event_id = f"{ctx.run_id}-{status}"
    if ctx.broker.last_event_id == event_id:
        return
    event: BrokeredEvent = {
        "id": event_id,
        "event": event_names.MESSAGE_END,
        "data": {"usage": {}, "content": "", "status": status},
    }
    await _publish_owner_events(ctx, [event])


async def _publish_stale(ctx: StreamCtx, *, reason: str) -> None:
    event_id = f"{ctx.run_id}-stale"
    event: BrokeredEvent = {
        "id": event_id,
        "event": event_names.STALE,
        "data": {
            "reason": reason,
            "run_id": ctx.run_id,
            "last_event_id": ctx.broker.last_event_id,
        },
    }
    await _publish_owner_events(ctx, [event])


def _audit_action_for_terminal_status(status: conversation_run_service.RunStatus) -> str | None:
    if status == "completed":
        return "conversation.run_complete"
    if status == "canceled":
        return "conversation.run_canceled"
    if status == "interrupted":
        return "conversation.run_interrupted"
    if status == "stale":
        return "conversation.run_stale"
    if status == "failed":
        return "conversation.run_failed"
    return None


async def _record_run_audit(
    *,
    action: str,
    run: ConversationRun,
    user: CurrentUser,
    status: str | None = None,
    tenant: TenantScoped,
) -> None:
    async with _tenant_session(tenant) as session:
        fence = current_run_fence()
        if fence is None or fence.contract_version is None:
            company = await session.scalar(
                select(Tenant.id)
                .where(Tenant.id == tenant.tenant_id)
                .with_for_update(read=True, key_share=True)
            )
            if company is None:
                raise RunOwnershipLost("Chat run company is unavailable")
        await lock_current_output(
            session,
            conversation_id=run.conversation_id,
            run_id=run.id,
            allow_canceling=True,
            allow_terminal=status != "running",
        )
        await record_conversation_run_audit(
            session,
            action=action,
            run=run,
            user=user,
            status=status,
        )
        await session.commit()


async def _activate_latest_branch_leaf_if_needed(
    *,
    target: WorkerConversationTarget,
    moldy_source: str,
    final_status: conversation_run_service.RunStatus,
) -> None:
    if final_status != "completed" or moldy_source not in {"edit", "regenerate"}:
        return
    async with _tenant_session(target.context) as session:
        conversation = await load_worker_conversation(session, target)
        if conversation is None:
            return
        try:
            tree = await thread_branch_service.build_message_tree(
                worker_attr("get_checkpointer")(),
                str(target.conversation_id),
                active_checkpoint_id=None,
            )
        except Exception:
            logger.warning(
                "failed to resolve latest branch leaf after %s run conversation_id=%s",
                moldy_source,
                target.conversation_id,
                exc_info=True,
            )
            return
        if not tree.active_checkpoint_id:
            return
        conversation = await load_worker_conversation(session, target)
        if conversation is None:
            return
        conversation.active_branch_checkpoint_id = tree.active_checkpoint_id
        await session.commit()


def _trace_status_for_run(
    status: conversation_run_service.RunStatus,
) -> Literal["completed", "failed"]:
    if status in {"completed", "interrupted", "canceled"}:
        return "completed"
    return "failed"


async def _prepare_turn_attachment_inputs(
    run_id: uuid.UUID,
    target: WorkerConversationTarget,
    model_id: str | None,
    attachment_ids: list[uuid.UUID] | None,
    input_payload: Any,
    *,
    tag_input: bool,
) -> tuple[Any, Any]:
    """Load the conversation's attachments for the model and tag a new input (1A).

    Runs before the graph starts, in its own session. A new input's attachments
    are recorded on the run row; a resume only reloads the files for its history.
    """

    from app.services.chat.attachment_inputs import prepare_attachment_inputs

    async with _tenant_session(target.context) as session:
        return await prepare_attachment_inputs(
            session,
            run_id=run_id,
            conversation_id=target.conversation_id,
            context=target.context,
            model_id=model_id,
            attachment_ids=attachment_ids,
            input_payload=input_payload,
            tag_input=tag_input,
        )


async def _backfill_turn_attachments(
    target: WorkerConversationTarget, attachment_ids: list[uuid.UUID]
) -> None:
    """Stamp this send's uploads with the turn's user message id (M1).

    Runs once at finalize, after the turn's HumanMessage is in the checkpoint,
    in its own session so it can't poison the run-teardown transaction.
    """

    from app.services import chat_service

    async with _tenant_session(target.context) as session:
        fence = current_run_fence()
        if fence is not None:
            await lock_current_output(
                session,
                conversation_id=target.conversation_id,
                run_id=fence.run_id,
                allow_terminal=True,
            )
        if fence is not None and fence.contract_version == 1:
            # The publish check locked this conversation before the run row.
            # Recheck readership without re-entering the parent lock sequence.
            conversation = await require_private_conversation(
                session, target.conversation_id, target.context
            )
            message_id = await chat_service.resolve_turn_user_message_id(
                session, conversation, attachment_ids=attachment_ids
            )
        else:
            conversation = await load_worker_conversation(session, target)
            if conversation is None:
                return
            message_id = await chat_service.resolve_turn_user_message_id(session, conversation)
        if not message_id:
            return
        await chat_service.link_attachments_to_message(
            session,
            attachment_ids=attachment_ids,
            message_id=message_id,
            conversation_id=conversation.id,
            context=target.context,
        )
        await session.commit()


async def _forget_refused_input(
    target: WorkerConversationTarget,
    run_id: uuid.UUID,
    refused_preview: str | None = "",
    steer_message_ids: Collection[str] = (),
) -> None:
    """Drop the copies of a refused request kept outside the conversation history.

    The run's input preview feeds memory recall and consolidation, and a first message
    becomes the conversation title; neither may keep what a guardrail or the provider
    refused. The history itself keeps what the user wrote.
    """
    from app.services.chat.chat_execution_preparation import conversation_title_from_content

    async with _tenant_session(target.context) as session:
        run = await session.get(ConversationRun, run_id)
        conversation = await load_worker_conversation(session, target)
        if run is None or conversation is None:
            return
        run = await origin_run(session, run) or run
        runs = [run] if refused_preview is not None else []
        if run.source == "regenerate" and refused_preview:
            matches = await session.scalars(
                select(ConversationRun).where(
                    ConversationRun.conversation_id == conversation.id,
                    ConversationRun.input_preview == refused_preview,
                    ConversationRun.id != run.id,
                )
            )
            runs.extend(matches)
        queued_inputs = await session.scalars(
            select(ConversationRunInput).where(
                ConversationRunInput.conversation_id == conversation.id,
                ConversationRunInput.run_id.in_([item.id for item in runs]),
            )
        )
        bound_inputs = list(queued_inputs)
        for queued in bound_inputs:
            queued.input_payload = refused_payload(queued.id, queued.input_payload)
        bound_ids = {item.id for item in bound_inputs}
        if steer_message_ids or bound_ids:
            steers = await session.scalars(
                select(ConversationRunSteer).where(
                    ConversationRunSteer.conversation_id == conversation.id,
                    or_(
                        ConversationRunSteer.run_id == run_id,
                        ConversationRunSteer.run_id == run.id,
                        ConversationRunSteer.queued_input_id.in_(bound_ids),
                    ),
                )
            )
            for steer in steers:
                if (
                    steer_message_id(steer.id) not in steer_message_ids
                    and steer.queued_input_id not in bound_ids
                ):
                    continue
                masked = mask_secret_spans(steer.text)
                if masked != steer.text:
                    steer.refused_text_digest = refused_text_digest(steer.id, steer.text)
                    steer.text = masked
        for item in runs:
            if item.input_preview and conversation.title == conversation_title_from_content(
                item.input_preview
            ):
                conversation.title = "새 대화"
            item.input_preview = REFUSED_INPUT_PREVIEW
        await session.commit()


async def _prepare_turn_guardrails(
    run_id: uuid.UUID,
    target: WorkerConversationTarget,
    agent_id: str | None,
    runtime_profile: str,
    *,
    resume: bool,
) -> Any:
    """Resolve and pin the run's guardrail rules and tool risk actions (a resume reuses them)."""

    from app.guardrails.events import parse_uuid
    from app.guardrails.pinning import pin_run_guardrails

    async with _tenant_session(target.context) as session:
        return await pin_run_guardrails(
            session,
            run_id=run_id,
            conversation_id=target.conversation_id,
            context=target.context,
            agent_id=parse_uuid(agent_id),
            runtime_profile=runtime_profile,
            resume=resume,
        )
