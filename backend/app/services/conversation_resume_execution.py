"""Authorize, record, and dispatch an answer to a pending conversation interrupt."""

from __future__ import annotations

import asyncio
import time
import uuid
from collections.abc import Awaitable, Callable
from typing import Any

from fastapi import HTTPException, Request
from sqlalchemy.ext.asyncio import AsyncSession

from app.agent_runtime.executor import resume_agent_stream_langgraph
from app.agent_runtime.memory_paths import origin_run_path
from app.approvals.recording import claim_resume
from app.approvals.service import ApprovalStale
from app.authz.conversation_scope import require_conversation_agent_id
from app.authz.org_context import OrgContext
from app.authz.organization_execution_gateway import prepare_delivery_key
from app.conversation_runs.commands import store_respond
from app.conversation_runs.jobs import enqueue_stored_run
from app.conversation_runs.site import requires_task_worker, runs_on_worker
from app.dependencies import CurrentUser
from app.exceptions import ConflictError
from app.models.conversation import Conversation
from app.schemas.conversation_resume import InputRespondParams
from app.services import chat_service, conversation_run_service, conversation_run_worker
from app.services.agent_execution_owner import OwnedExecutionRequest, admit_chat_execution
from app.services.conversation_audit_service import record_conversation_audit
from app.services.conversation_continuation_gate import require_unprotected_resume
from app.services.conversation_pending_interrupts import (
    interrupts_from_tasks,
    load_pending_interrupt_tasks,
)
from app.services.conversation_resume_checkpoint_args import (
    RedactedResumeArgsUnavailable,
    restore_redacted_resume_payload,
)
from app.services.conversation_resume_types import resume_decision_metadata, resume_run_interrupt_id
from app.services.conversation_resume_validation import (
    ResumeRefused,
    build_resume_payload,
    validate_resume_payload,
)
from app.services.conversation_run_execution import AgentStreamExecutor
from app.services.conversation_session_consent import (
    SessionConsentPayload,
    SessionConsentTarget,
    apply_session_consent_decisions,
)
from app.services.conversation_stream_service import resolve_agent_context
from app.workflows.tool_waits import adapt_resume as adapt_workflow_resume

StartConversationRun = Callable[..., Awaitable[Any]]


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


async def resume_conversation(
    *,
    conversation: Conversation,
    params: InputRespondParams,
    request_id: int | str | None,
    request: Request | None,
    db: AsyncSession,
    user: CurrentUser,
    context: OrgContext,
    start_run: StartConversationRun | None = None,
    executor_fn: AgentStreamExecutor = resume_agent_stream_langgraph,
    approval_channel: str = "chat",
    approval_run_id: uuid.UUID | None = None,
    wait_for_parent: bool = False,
) -> uuid.UUID:
    resume = build_resume_payload(params)
    expected_parent_id = None
    if wait_for_parent and resume.interrupt_id:
        # The public command has only performed private reads here. Its execution
        # locks would block the worker's terminal trace FK insert while we wait.
        expected_parent_id = await _wait_for_interrupted_parent_run(
            db, conversation=conversation, context=context
        )
    await chat_service.require_executable_conversation(db, conversation.id, context)
    if not resume.interrupt_id:
        raise ResumeRefused(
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
        raise ResumeRefused(
            code="RESUME_NOT_FOUND",
            message="Resume run requires an interrupted parent run",
        )

    web_resume = await require_unprotected_resume(db, conversation, context, parent_run)
    tasks = await load_pending_interrupt_tasks(db, conversation, user_id=user.id, context=context)
    pending_interrupts = interrupts_from_tasks(tasks)
    validation_error = validate_resume_payload(resume, pending_interrupts)
    if validation_error is not None:
        raise validation_error
    try:
        input_payload = await restore_redacted_resume_payload(
            conversation=conversation,
            resume=resume,
            pending_interrupts=pending_interrupts,
            db=db,
            context=context,
        )
    except RedactedResumeArgsUnavailable as exc:
        raise ResumeRefused(
            code="REDACTED_EDIT_REQUIRES_REPLACEMENT",
            message="Edited tool args still contain redacted placeholders that cannot be restored",
        ) from exc
    run_interrupt_id = resume_run_interrupt_id(resume, parent_run.interrupt_id)

    try:
        await chat_service.prepare_resumed_conversation(
            db, conversation.id, context, resume, commit_policy_snapshot=not web_resume
        )
    except ConflictError as exc:
        raise ResumeRefused(
            code=exc.code,
            message=exc.message,
            status_code=exc.status,
        ) from exc
    # Session consent must be durable before the resumed Agent is rebuilt.
    consented_tools = await apply_session_consent_decisions(
        db,
        SessionConsentTarget(conversation.id, context),
        SessionConsentPayload(resume, pending_interrupts),
    )
    await db.commit()
    await chat_service.require_executable_conversation(db, conversation.id, context)
    restricted = bool((parent_run.metadata_json or {}).get("goal_followup_input_id"))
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
        # Consent and runtime hydration have committed in separate transactions. Recheck
        # the current policy under the same execution lock that will write the private answer.
        if web_resume:
            if handed:
                await prepare_delivery_key(db, context)
            await chat_service.require_executable_conversation(db, conversation.id, context)
            await require_unprotected_resume(db, conversation, context, parent_run)
        accepted = await admit_chat_execution(
            db,
            OwnedExecutionRequest(
                conversation_id=conversation.id,
                root_agent_id=require_conversation_agent_id(conversation),
                context=context,
                source="chat",
                run_source="resume",
                store_private_command=handed,
                input_preview=None,
                parent_run_id=parent_run.id,
                interrupt_id=run_interrupt_id,
                run_metadata={
                    "protocol": "langgraph_v3",
                    "command_id": request_id,
                    "parent_run_id": str(parent_run.id),
                    **resume_decision_metadata(resume, pending_interrupts),
                },
            ),
        )
    except ConflictError as exc:
        raise ResumeRefused(
            code=exc.code,
            message=exc.message,
            status_code=exc.status,
        ) from exc
    except HTTPException as exc:
        if exc.status_code == 409:
            raise ResumeRefused(code="MULTITASK_REJECTED", message=str(exc.detail)) from exc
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
        raise ResumeRefused(
            code="STALE_INTERRUPT",
            message=f"the approval request is already {exc.status}",
            status_code=409,
        ) from exc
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
        await store_respond(db, context, resumed, params=params)
        await enqueue_stored_run(db, context, run_id)
    await db.commit()

    if not handed:
        await (start_run or conversation_run_worker.start_conversation_run)(
            run_id=run_id,
            conversation_id=conversation.id,
            cfg=cfg,
            user=user,
            input_payload=input_payload,
            moldy_source="resume",
            executor_fn=executor_fn,
        )
    return run_id
