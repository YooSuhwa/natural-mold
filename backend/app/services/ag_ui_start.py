"""Accept a new AG-UI user turn using the conversation's existing durable worker."""

from __future__ import annotations

from uuid import UUID

from ag_ui.core import RunAgentInput
from fastapi import HTTPException, Request
from sqlalchemy.ext.asyncio import AsyncSession

from app.agent_runtime.runtime.models import validate_middleware_model_routes
from app.authz.org_context import OrgContext
from app.conversation_gate.admission_versions import recheck_detector_version
from app.conversation_gate.decisions import GateReason, GateRejected
from app.conversation_gate.ingress import admit
from app.conversation_runs.inbox import (
    UserMessage,
    admit_inbox_post,
    inbox_gate_value,
    post_to_inbox,
)
from app.conversation_runs.sources import web_input_path
from app.dependencies import CurrentUser
from app.error_codes import conversation_not_found
from app.models.conversation import (
    ASSISTANT_EDIT_SOURCE,
    DEDICATED_CHAT_SOURCES,
    INDEPENDENT_JOB_SOURCE,
    WORKFLOW_EDIT_SOURCE,
    Conversation,
)
from app.models.conversation_run_input import JsonValue
from app.schemas.conversation_graph_input import is_omitted_user_message
from app.services import chat_service, conversation_run_service
from app.services.ag_ui_commands import (
    AgUiRunBinding,
    CommandAdmission,
    bind_command,
    load_run_binding,
)
from app.services.ag_ui_start_effects import apply_start_effects, authorize_start_attachments
from app.services.ag_ui_start_input import (
    OMITTED_MEDIA_SUFFIX,
    parse_start_input,
    retry_request_id,
    web_request_id,
)
from app.services.ag_ui_web_gate import CheckedPost, WebIntake, recheck_web_intake
from app.services.chat_resource_context_integration import (
    QueuedResourceContextInput,
    freeze_queued_resource_context_payload,
)
from app.services.chat_resource_context_sources import ResourceContextScope
from app.services.conversation_agent_context import resolve_agent_context
from app.services.conversation_run_queue_payload import input_preview, string_content
from app.services.conversation_run_queue_promotion import interrupt_active_for_input
from app.tenancy.limits import Subject, UsageLimits


def _queued_message_identity(payload: dict[str, JsonValue]) -> tuple[UUID, bool]:
    messages = payload.get("messages")
    if not isinstance(messages, list) or len(messages) != 1:
        raise ValueError("Expected one normalized AG-UI user message")
    message = messages[0]
    if not isinstance(message, dict) or message.get("role") != "user":
        raise ValueError("Expected a normalized AG-UI user message")
    message_id = message.get("id")
    if not isinstance(message_id, str):
        raise ValueError("Missing server-generated user message ID")
    return UUID(message_id), is_omitted_user_message(message)


async def accept_start(
    *,
    db: AsyncSession,
    context: OrgContext,
    user: CurrentUser,
    conversation: Conversation,
    request: Request,
    run_input: RunAgentInput,
    admission: CommandAdmission,
    intake: WebIntake | None = None,
    checked: CheckedPost | None = None,
) -> AgUiRunBinding:
    """Bind the validated command and work to the caller's open admission transaction."""
    if (
        admission.context != context
        or admission.conversation_id != conversation.id
        or user.id != context.user_id
        or admission.public_run_id != run_input.run_id
    ):
        raise conversation_not_found()
    if admission.existing is not None:
        return admission.existing
    parsed = parse_start_input(run_input, conversation.id)
    if conversation.source == INDEPENDENT_JOB_SOURCE:
        raise HTTPException(409, "Independent job conversations accept only approval resumes")
    if conversation.source in DEDICATED_CHAT_SOURCES and (
        parsed.operation not in {"send", "retry"}
        or parsed.attachment_ids
        or "resource_context" in parsed.input_payload
        or parsed.strategy == "interrupt"
    ):
        raise HTTPException(422, "This conversation accepts text turns and retries")
    if conversation.source == WORKFLOW_EDIT_SOURCE and parsed.operation == "send":
        from app.services.workflow_editor_conversation import require_workflow_editor
        from app.workflows.service import stale_draft

        if parsed.workflow_revision is None:
            raise HTTPException(422, "A workflow edit requires the saved draft revision")
        text = input_preview(parsed.input_payload)
        if text is None or not text.strip() or len(text) > 4000:
            raise HTTPException(422, "A workflow edit requires 1 to 4000 characters")
        workflow = await require_workflow_editor(db, conversation, context)
        if workflow.draft_revision != parsed.workflow_revision:
            raise stale_draft(workflow.draft_revision)
        parsed.input_payload["workflow_revision"] = parsed.workflow_revision
    elif parsed.workflow_revision is not None:
        raise HTTPException(422, "The draft revision belongs to a new workflow editing turn")
    if (
        conversation.source == ASSISTANT_EDIT_SOURCE
        and conversation.assistant_initial_text is not None
    ):
        initial = f"assistant-initial:{conversation.id}"
        if run_input.run_id == initial:
            messages = parsed.input_payload.get("messages")
            first = messages[0] if isinstance(messages, list) and messages else None
            if (
                not isinstance(first, dict)
                or string_content(first.get("content")) != conversation.assistant_initial_text
            ):
                raise HTTPException(409, "The first message must match the recorded handoff")
        elif await load_run_binding(db, context, conversation.id, initial) is None:
            raise HTTPException(409, "The recorded first message must start this conversation")
    if await conversation_run_service.get_latest_interrupted_run(
        db, conversation_id=conversation.id, context=context
    ):
        raise HTTPException(409, "Resolve the pending approval before sending another input")
    agent_id = await chat_service.prepare_executable_conversation(
        db, conversation.id, context, commit_policy_snapshot=False
    )
    if parsed.operation in {"send", "retry"}:
        await UsageLimits.check(
            db,
            Subject(
                tenant_id=context.tenant_id,
                org_id=context.org_id,
                user_id=context.user_id,
                agent_id=agent_id,
            ),
        )
    cfg = await resolve_agent_context(
        db, conversation.id, user, context=context, checkpoint_id=parsed.checkpoint_id
    )
    validate_middleware_model_routes(cfg)
    if parsed.operation == "edit" or parsed.operation == "regenerate":
        from app.services.ag_ui_fork import accept_fork
        from app.services.conversation_continuation_gate import fork_policy

        operation = parsed.operation
        policy = await fork_policy(db, conversation, context, cfg.runtime_profile)
        if policy is not None:
            parsed = parse_start_input(run_input, conversation.id, protected=True)
            if not parsed.expected_head:
                raise GateRejected(GateReason.UNSUPPORTED_FIELD)
        assert parsed.checkpoint_id is not None  # noqa: S101 - validated fork controls
        return await accept_fork(
            db=db,
            context=context,
            user=user,
            conversation=conversation,
            request=request,
            admission=admission,
            operation=operation,
            policy=policy,
            cfg=cfg,
            checkpoint_id=parsed.checkpoint_id,
            expected_head=parsed.expected_head,
            input_payload=parsed.input_payload,
            attachment_ids=parsed.attachment_ids,
        )

    if intake is not None:
        recheck_web_intake(
            db, intake, conversation, cfg.runtime_profile, inspected=checked is not None
        )
    payload = checked.post.input_payload if checked is not None else parsed.input_payload
    attachments = checked.post.attachment_ids if checked else parsed.attachment_ids
    request_id = web_request_id(run_input.run_id)
    if parsed.retry_input_id is not None:
        from app.services.ag_ui_retry import load_retry_start, recheck_protected_retry

        if checked is not None:
            if (
                checked.retry_source is None
                or checked.retry_source.input_id != parsed.retry_input_id
            ):
                raise GateRejected(GateReason.INVALID_ADMISSION)
            await recheck_protected_retry(
                db, context, conversation.id, agent_id, checked.retry_source
            )
            if intake is not None and intake.policy.mode == "off":
                if checked.proof.policy is None or checked.proof.policy.mode == "off":
                    raise GateRejected(GateReason.INVALID_ADMISSION)
                await recheck_detector_version(db, checked.proof.policy, historical=True)
        else:
            payload, attachments = await load_retry_start(
                db,
                context=context,
                conversation=conversation,
                input_id=parsed.retry_input_id,
                public_run_id=admission.public_run_id,
            )
        request_id = retry_request_id(parsed.retry_input_id)
    input_id, omitted_media = _queued_message_identity(payload)
    if omitted_media:
        request_id += OMITTED_MEDIA_SUFFIX
    await authorize_start_attachments(
        db, context, conversation.id, attachments, require_linked=parsed.operation == "retry"
    )
    resource_scope = ResourceContextScope(context, agent_id, conversation.id)
    if checked is not None:
        from app.services.chat_resource_context_integration import (
            reauthorize_resource_context_payload,
        )

        # Keep the exact inspected snapshot. Recheck ownership under the admission locks.
        await reauthorize_resource_context_payload(db, resource_scope, payload)
        frozen = payload
    else:
        frozen = await freeze_queued_resource_context_payload(
            db, resource_scope, QueuedResourceContextInput(conversation.id, request_id, payload)
        )
    post = UserMessage(
        conversation_id=conversation.id,
        context=context,
        client_request_id=request_id,
        input_payload=frozen,
        attachment_ids=attachments,
        priority=100 if parsed.strategy == "interrupt" else 0,
        input_id=input_id,
        gate_path=web_input_path(conversation.source, cfg.runtime_profile),
    )
    if intake is None:
        enqueued = await admit_inbox_post(db, post)
    else:
        if checked is not None:
            proof = checked.proof
        elif intake.policy.mode == "off":
            scope, value = inbox_gate_value(post)
            _, proof = await admit(intake.policy, scope, value)
        else:
            raise GateRejected(GateReason.INVALID_ADMISSION)
        enqueued = await post_to_inbox(
            db, post, admitted=proof, policy_version=proof.policy_version
        )
    if not enqueued.created:
        raise HTTPException(409, "This conversation input was already submitted")
    await apply_start_effects(
        db,
        context=context,
        user=user,
        conversation=conversation,
        request=request,
        admitted=checked.proof if checked else None,
        message_preview=input_preview(payload),
        attachment_ids=attachments,
        source="ag_ui",
        cfg=cfg,
        queued_input=enqueued.queued,
    )
    if parsed.strategy == "interrupt":
        active = await interrupt_active_for_input(
            db,
            conversation_id=conversation.id,
            context=context,
            user=user,
            request=request,
            admitted=checked.proof if checked else None,
        )
        if active is not None:
            request.state.ag_ui_predecessor_id = active.id
    return await bind_command(db, admission, input_id=enqueued.queued.id)


async def wake_queued_start(request: Request, conversation_id: UUID) -> None:
    """Wake committed work locally; the durable queue and lease supervise it across hosts."""
    predecessor_id = getattr(request.state, "ag_ui_predecessor_id", None)
    if predecessor_id is not None:
        from app.services.conversation_run_worker import get_run_task_registry

        get_run_task_registry().request_cancel(predecessor_id, reason="steer")
    else:
        from app.services.conversation_run_queue_worker import dispatch_next_for_conversation

        await dispatch_next_for_conversation(conversation_id)
