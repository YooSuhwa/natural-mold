"""``run.start`` checkpoint/fork seed block, protocol message helpers, ``input.respond``."""

from __future__ import annotations

import asyncio
import time
import uuid
from collections.abc import Awaitable, Callable
from typing import TYPE_CHECKING, Any

from fastapi import HTTPException, Request
from fastapi.responses import JSONResponse
from langchain_core.messages import BaseMessage, HumanMessage
from sqlalchemy.ext.asyncio import AsyncSession

from app.agent_runtime.memory_paths import origin_run_path
from app.approvals.recording import claim_resume
from app.approvals.service import ApprovalStale
from app.authz.conversation_scope import require_conversation_agent_id
from app.authz.org_context import OrgContext
from app.conversation_runs.commands import store_respond
from app.conversation_runs.jobs import enqueue_stored_run
from app.conversation_runs.site import requires_task_worker, runs_on_worker
from app.dependencies import CurrentUser
from app.exceptions import ConflictError
from app.models.conversation import Conversation
from app.routers.conversation_agent_protocol_consent import apply_session_consent_decisions
from app.routers.conversation_agent_protocol_contracts import (
    AgentCommandRequest,
    command_error,
    command_success,
)
from app.routers.conversation_agent_protocol_interrupts import (
    interrupts_from_tasks,
    load_pending_interrupt_tasks,
)
from app.routers.conversation_agent_protocol_resume import (
    build_resume_payload,
    resume_decision_metadata,
    resume_run_interrupt_id,
    validate_resume_payload,
)
from app.routers.conversation_agent_protocol_resume_redaction import (
    RedactedResumeArgsUnavailable,
    restore_redacted_resume_payload,
)
from app.routers.conversation_agent_protocol_runtime import cfg_agent_uuid
from app.routers.conversation_protocol_messages import (
    messages_from_protocol_input as _messages_from_protocol_input,
)
from app.routers.conversation_protocol_start import RunStartEntry, RunStartValidated
from app.routers.session_consent_scope import SessionConsentPayload, SessionConsentTarget
from app.services import chat_service, conversation_run_service
from app.services.agent_execution_owner import OwnedExecutionRequest, accept_owned_execution
from app.services.chat_resource_context_payload import resource_context_user_message
from app.services.conversation_audit_service import record_conversation_audit
from app.services.conversation_stream_service import resolve_agent_context
from app.workflows.tool_waits import adapt_resume as adapt_workflow_resume

if TYPE_CHECKING:
    from app.services.conversation_run_service import RunSource

StartConversationRun = Callable[..., Awaitable[Any]]
AgentStreamExecutor = Callable[..., Any]


def _commands_attr(name: str) -> Any:
    """Resolve a patchable name through the protocol commands facade at call time."""
    from app.routers import conversation_agent_protocol_commands

    return getattr(conversation_agent_protocol_commands, name)


def run_start_source(validated: RunStartValidated) -> RunSource:
    """``chat``, or for a start from a checkpoint ``edit`` (new input) or ``regenerate``."""
    if not validated.resolved_checkpoint_id:
        return validated.run_source
    appended = _messages_from_protocol_input(validated.runtime_input_payload)
    return "edit" if appended or validated.attachment_ids else "regenerate"


async def seed_run_start(entry: RunStartEntry, validated: RunStartValidated) -> dict[str, Any]:
    """The input the run starts from: for a fork, rebuilt from its checkpoint."""
    if not validated.resolved_checkpoint_id:
        return validated.runtime_input_payload
    return await build_protocol_fork(
        entry.db,
        entry.context,
        conversation_id=entry.conversation.id,
        checkpoint_id=validated.resolved_checkpoint_id,
        stored=validated.runtime_input_payload,
        has_attachments=bool(validated.attachment_ids),
    )


async def build_protocol_fork(
    db: AsyncSession,
    context: OrgContext,
    *,
    conversation_id: uuid.UUID,
    checkpoint_id: str,
    stored: dict[str, Any],
    has_attachments: bool,
) -> dict[str, Any]:
    # Render references while messages are still JSON. Rendering after the fork would
    # replace its LangGraph Overwrite, dropping the branch history and the edited text.
    submitted = _messages_from_protocol_input(stored)
    materialized = resource_context_user_message(stored)
    append = submitted if materialized is stored else _messages_from_protocol_input(materialized)
    if has_attachments and not submitted:
        # A file-only edit owns its files even when it also cites a resource excerpt.
        append.append(HumanMessage(content=""))
    return await _commands_attr("_fork_overwrite_input")(
        db=db,
        context=context,
        conversation_id=conversation_id,
        checkpoint_id=checkpoint_id,
        append_messages=append,
        drop_trailing_assistant=not submitted and not has_attachments,
    )


async def _fork_overwrite_input(
    *,
    db: AsyncSession,
    context: OrgContext,
    conversation_id: uuid.UUID,
    checkpoint_id: str,
    append_messages: list[BaseMessage],
    drop_trailing_assistant: bool = False,
) -> dict[str, Any]:
    from app.agent_runtime.conversation_checkpointer import conversation_checkpointer
    from app.services.thread_branch_service import build_fork_overwrite_input

    return await build_fork_overwrite_input(
        await conversation_checkpointer(str(conversation_id), context, db=db),
        str(conversation_id),
        checkpoint_id,
        append=append_messages,
        drop_trailing_assistant=drop_trailing_assistant,
        track_attachment_input=True,
    )


# M8-2 — 인터럽트 SSE 이벤트는 스트림 도중 즉시 클라이언트에 flush되지만,
# 부모 run의 "interrupted" 상태 커밋은 워커 finalize 단계다. 카드가 보이자마자
# 승인하면 전이 전에 resume이 도착할 수 있어, 활성 run이 전이를 마칠 때까지
# 짧게 기다린다 (활성 run이 아예 없으면 진짜 not-found — 즉시 포기).
_RESUME_INTERRUPT_WAIT_TIMEOUT_S = 2.0
_RESUME_INTERRUPT_WAIT_INTERVAL_S = 0.05


async def _wait_for_interrupted_parent_run(
    db: AsyncSession,
    *,
    conversation: Conversation,
    context: OrgContext,
) -> uuid.UUID | None:
    """Pin an owned parent before execution locks can block its terminal trace insert."""
    deadline = time.monotonic() + _RESUME_INTERRUPT_WAIT_TIMEOUT_S
    candidate = await conversation_run_service.resume_candidate_status(db, conversation, context)
    if candidate is None:
        return None
    run_id, status = candidate
    while status in {"queued", "running"} and time.monotonic() < deadline:
        await asyncio.sleep(_RESUME_INTERRUPT_WAIT_INTERVAL_S)
        fresh = await conversation_run_service.resume_candidate_status(
            db, conversation, context, run_id=run_id
        )
        if fresh is None:
            break
        _, status = fresh
    return run_id


async def _handle_input_respond_command(
    *,
    conversation: Conversation,
    command: AgentCommandRequest,
    request: Request | None,
    db: AsyncSession,
    user: CurrentUser,
    context: OrgContext,
    start_run: StartConversationRun,
    executor_fn: AgentStreamExecutor,
    approval_channel: str = "chat",
    approval_run_id: uuid.UUID | None = None,
    wait_for_parent: bool = False,
) -> JSONResponse:
    resume = build_resume_payload(command.params)
    expected_parent_id = None
    if wait_for_parent:
        # The public command has only performed private reads here. Its execution
        # locks would block the worker's terminal trace FK insert while we wait.
        if resume.interrupt_id:
            expected_parent_id = await _wait_for_interrupted_parent_run(
                db, conversation=conversation, context=context
            )
        await chat_service.require_executable_conversation(db, conversation.id, context)
    if not resume.interrupt_id:
        return command_error(
            command,
            code="INVALID_INPUT_RESPOND",
            message="input.respond requires interrupt_id or responses[0].interrupt_id",
        )

    parent_run = await conversation_run_service.get_latest_interrupted_run(
        db,
        conversation_id=conversation.id,
        context=context,
    )
    if (
        parent_run is None
        or (wait_for_parent and parent_run.id != expected_parent_id)
        or (approval_run_id is not None and parent_run.id != approval_run_id)
    ):
        return command_error(
            command,
            code="RESUME_NOT_FOUND",
            message="Resume run requires an interrupted parent run",
        )

    tasks = await load_pending_interrupt_tasks(db, conversation, user_id=user.id, context=context)
    validation_error = validate_resume_payload(resume, interrupts_from_tasks(tasks))
    if validation_error is not None:
        return validation_error.response(command)
    try:
        input_payload = await restore_redacted_resume_payload(
            conversation=conversation,
            resume=resume,
            pending_interrupts=interrupts_from_tasks(tasks),
            db=db,
            context=context,
        )
    except RedactedResumeArgsUnavailable:
        return command_error(
            command,
            code="REDACTED_EDIT_REQUIRES_REPLACEMENT",
            message="Edited tool args still contain redacted placeholders that cannot be restored",
        )
    run_interrupt_id = resume_run_interrupt_id(resume, parent_run.interrupt_id)

    try:
        await chat_service.prepare_resumed_conversation(db, conversation.id, context, resume)
    except ConflictError as exc:
        return command_error(
            command,
            code=exc.code,
            message=exc.message,
            status_code=exc.status,
        )
    # Session consent must be durable before the resumed Agent is rebuilt.
    consented_tools = await apply_session_consent_decisions(
        db,
        SessionConsentTarget(conversation.id, context),
        SessionConsentPayload(resume, interrupts_from_tasks(tasks)),
    )
    await db.commit()
    await chat_service.require_executable_conversation(db, conversation.id, context)
    restricted = parent_run is not None and bool(
        (parent_run.metadata_json or {}).get("goal_followup_input_id")
    )
    cfg = await resolve_agent_context(
        db,
        conversation.id,
        user,
        context=context,
        include_subagents=not restricted,
    )
    # Plan 15 (5.2): a resumed schedule or API run keeps its path (inbox resumes come here).
    cfg.run_path = await origin_run_path(db, parent_run)
    # 순번 23 W2c: a workflow step keeps its output schema and keeps waiting for the inbox.
    await adapt_workflow_resume(db, parent_run, cfg)
    await db.commit()
    # Decided before the acceptance writes anything: a run worker starts the resumed run
    # from the answer stored with it, whoever recorded the decision (the chat, the approval
    # inbox, the expiry sweep, a finished workflow).
    from app.services import conversation_run_queue_worker

    handed = await requires_task_worker(
        db, conversation.id, conversation.source
    ) or await runs_on_worker(
        conversation_run_queue_worker._session_factory()  # noqa: SLF001
    )

    try:
        accepted = await accept_owned_execution(
            db,
            OwnedExecutionRequest(
                conversation_id=conversation.id,
                root_agent_id=cfg_agent_uuid(conversation),
                context=context,
                source="chat",
                run_source="resume",
                store_private_command=handed,
                input_preview=None,
                parent_run_id=parent_run.id,
                interrupt_id=run_interrupt_id,
                run_metadata={
                    "protocol": "langgraph_v3",
                    "command_id": command.id,
                    "parent_run_id": str(parent_run.id),
                    **resume_decision_metadata(resume, interrupts_from_tasks(tasks)),
                },
            ),
        )
    except ConflictError as exc:
        return command_error(
            command,
            code=exc.code,
            message=exc.message,
            status_code=exc.status,
        )
    except HTTPException as exc:
        if exc.status_code == 409:
            return command_error(command, code="MULTITASK_REJECTED", message=str(exc.detail))
        raise
    try:
        # One decision per approval request (17.2): the inbox may have decided first.
        await claim_resume(
            db,
            parent_run_id=parent_run.id,
            responses={item.interrupt_id: item.response for item in resume.submitted},
            actor_id=user.id,
            resumed_run_id=accepted.run_id,
            channel=approval_channel,
        )
    except ApprovalStale as exc:
        await db.rollback()
        return command_error(
            command,
            code="STALE_INTERRUPT",
            message=f"the approval request is already {exc.status}",
            status_code=409,
        )
    await chat_service.touch_conversation(db, conversation.id, context)
    await record_conversation_audit(
        db,
        user=user,
        request=request,
        action="conversation.message_resume",
        conversation_id=conversation.id,
        agent_id=require_conversation_agent_id(conversation),
        metadata={
            "source": "langgraph_protocol",
            "interrupt_id": run_interrupt_id,
            **({"consented_tools": consented_tools} if consented_tools else {}),
        },
    )
    run_id = accepted.run_id
    if handed:
        # The answer is stored as it was submitted and the job is issued with the run. The
        # job is the transaction's last step (issuing it opens a savepoint).
        resumed = await conversation_run_service.get_run_for_user(
            db, conversation_id=conversation.id, run_id=run_id, context=context
        )
        if resumed is None:
            raise RuntimeError("accepted conversation run was not persisted")
        await store_respond(db, context, resumed, params=command.params)
        await enqueue_stored_run(db, context, run_id)
    await db.commit()

    if not handed:
        await start_run(
            run_id=run_id,
            conversation_id=conversation.id,
            cfg=cfg,
            user=user,
            input_payload=input_payload,
            moldy_source="resume",
            executor_fn=executor_fn,
        )
    return command_success(
        command,
        conversation=conversation,
        thread_id=str(conversation.id),
        run_id=str(run_id),
    )
