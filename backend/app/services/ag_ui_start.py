"""Accept a new AG-UI user turn using the conversation's existing durable worker."""

from __future__ import annotations

from collections.abc import Mapping
from uuid import UUID

from ag_ui.core import RunAgentInput
from fastapi import HTTPException, Request
from sqlalchemy import select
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
from app.credentials import connection_requirements as requirements
from app.dependencies import CurrentUser
from app.error_codes import conversation_not_found
from app.models.conversation import (
    ASSISTANT_EDIT_SOURCE,
    DEDICATED_CHAT_SOURCES,
    INDEPENDENT_JOB_SOURCE,
    ROOM_SOURCE,
    WORKFLOW_EDIT_SOURCE,
    Conversation,
)
from app.models.conversation_run_input import ConversationRunInput, JsonValue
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
from app.services.chat.secrets import require_masked_read
from app.services.chat_resource_context_integration import (
    QueuedResourceContextInput,
    freeze_queued_resource_context_payload,
)
from app.services.chat_resource_context_sources import ResourceContextScope
from app.services.conversation_agent_context import resolve_agent_context
from app.services.conversation_run_queue_payload import input_preview, string_content
from app.services.conversation_run_queue_promotion import interrupt_active_for_input
from app.services.returned_turns import end_unshown_wait
from app.services.tool_connection_wait_open import connection_wait_requested, open_input_wait
from app.services.tool_connection_wait_queue import is_held, supersede_retry_waits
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
    request: Request | None,
    run_input: RunAgentInput,
    admission: CommandAdmission,
    intake: WebIntake | None = None,
    checked: CheckedPost | None = None,
    queue_order: tuple[int, int] | None = None,
    audit_metadata: Mapping[str, str] | None = None,
) -> AgUiRunBinding:
    """Bind the validated command and work to the caller's open admission transaction.

    Without ``request`` (a command the server submits for the user) the command can
    neither fork nor interrupt the active run.

    A browser send that says it shows a wait card (``X-Moldy-Connection-Wait: 1``, or
    ``connectionWait=1`` in the address, which an older server's CORS check does not see)
    on an unprotected conversation, with the wait flag, waits instead of failing when every
    required connection is missing, expired or for its owner to repair (2-2): the input is
    saved pending with its ``input`` wait, whose id goes to
    ``request.state.tool_connection_wait_id``. A retry the user pressed ends the active
    retry wait of the same failed run and takes the failed input's place in the queue,
    as the server's retry would, so it runs before the inputs the wait held (2-A20h, D11).
    On a protected conversation the gate's admission (``checked``) binds the queue place,
    so a retry there, the user's or the server's, is queued as a new send would be.
    """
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
    from app.services import moldy_access_run
    from app.services.moldy_context import is_main_execution

    access = None
    if parsed.main or request is None and await is_main_execution(db, context, conversation.id):
        access = await moldy_access_run.admit(
            db,
            context,
            conversation.id,
            user.login_session_id,
            parsed.access_revision,
            attachments=bool(parsed.attachment_ids),
            retry=parsed.retry_input_id,
            internal=request is None,
        )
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
    waiting = await conversation_run_service.get_latest_interrupted_run(
        db, conversation_id=conversation.id, context=context
    )
    if waiting is not None and not await end_unshown_wait(db, context, waiting):
        raise HTTPException(409, "Resolve the pending approval before sending another input")
    agent_id = await chat_service.prepare_executable_conversation(
        db, conversation.id, context, commit_policy_snapshot=False
    )
    if request is not None:
        await require_masked_read(db, agent_id, context)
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
    collect = (
        request is not None
        and parsed.operation == "send"
        and connection_wait_requested(request)
        and checked is None
        and conversation.source != ROOM_SOURCE
        and (intake is None or intake.policy.mode == "off")
        and requirements.wait_enabled()
    )
    cfg = await resolve_agent_context(
        db,
        conversation.id,
        user,
        context=context,
        checkpoint_id=parsed.checkpoint_id,
        connection_mode="collect" if collect else "raise",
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
        if request is None:
            raise RuntimeError("A server-submitted command cannot fork the conversation")
        return await accept_fork(
            db=db,
            context=context,
            user=user,
            conversation=conversation,
            request=request,
            admission=admission,
            operation=operation,
            main=parsed.main,
            access=access,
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
        if request is not None and await supersede_retry_waits(db, context, parsed.retry_input_id):
            place = await db.execute(
                select(ConversationRunInput.priority, ConversationRunInput.position).where(
                    ConversationRunInput.id == parsed.retry_input_id
                )
            )
            queue_order = place.tuples().one()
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

        await reauthorize_resource_context_payload(db, resource_scope, payload)
        frozen = payload
    else:
        frozen = await freeze_queued_resource_context_payload(
            db, resource_scope, QueuedResourceContextInput(conversation.id, request_id, payload)
        )
    priority, position = 100 if parsed.strategy == "interrupt" else 0, None
    if queue_order is not None and checked is None:
        priority, position = queue_order
    post = UserMessage(
        conversation_id=conversation.id,
        context=context,
        client_request_id=request_id,
        input_payload=frozen,
        attachment_ids=attachments,
        priority=priority,
        position=position,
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
    if access:
        access.bind(db, context, enqueued.queued.id)
    if parsed.composer_refs or parsed.retry_input_id:
        from app.services.moldy_selections import bind

        await bind(
            db, context, enqueued.queued, parsed.main, parsed.composer_refs, parsed.retry_input_id
        )
    if request is not None and cfg.connection_requirements:
        wait = await open_input_wait(
            db,
            context=context,
            conversation_id=conversation.id,
            agent_id=agent_id,
            input_id=enqueued.queued.id,
            items=cfg.connection_requirements,
        )
        request.state.tool_connection_wait_id = wait.id
    await apply_start_effects(
        db,
        context=context,
        user=user,
        conversation=conversation,
        request=request,
        admitted=checked.proof if checked else None,
        message_preview=input_preview(enqueued.queued.input_payload),
        attachment_ids=attachments,
        source="ag_ui",
        cfg=cfg,
        queued_input=enqueued.queued,
        audit_metadata=audit_metadata,
    )
    if parsed.strategy == "interrupt":
        if request is None:
            raise RuntimeError("A server-submitted command cannot interrupt the active run")
        if not await is_held(db, enqueued.queued.id):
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
