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
from app.chat_recovery.admitted_resume import admitted_resume
from app.conversation_gate.reviewed_edits import refuse_private_edits
from app.conversation_runs.commands import store_respond
from app.conversation_runs.jobs import enqueue_stored_run
from app.conversation_runs.site import requires_task_worker, runs_on_worker
from app.credentials.run_resolution import connections_strict
from app.dependencies import CurrentUser
from app.exceptions import ConflictError
from app.models.conversation import Conversation
from app.schemas.conversation_resume import InputRespondParams
from app.services import chat_service, conversation_run_service, conversation_run_worker
from app.services.agent_execution_owner import OwnedExecutionRequest, admit_chat_execution
from app.services.chat.document_inputs import resume_documents_available
from app.services.connection_resume import left_out_by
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
from app.services.run_model_routing import routed_model_id
from app.workflows.tool_waits import adapt_resume as adapt_workflow_resume

StartConversationRun = Callable[..., Awaitable[Any]]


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
    from app.services.moldy_access_run import guard_resume

    await guard_resume(db, context, parent_run, resume)
    asked = {interrupt["id"]: interrupt["value"] for interrupt in pending_interrupts}
    await refuse_private_edits(
        db,
        context.tenant_id,
        [(item.response, asked.get(item.interrupt_id)) for item in resume.submitted],
    )
    if not await resume_documents_available(
        db, context, parent_run, {item.interrupt_id: item.response for item in resume.submitted}
    ):
        raise ResumeRefused(
            code="DOCUMENT_UNAVAILABLE",
            message="문서를 열 수 없어 승인하지 못했습니다. 문서를 다시 선택해 주세요.",
            status_code=409,
        )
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
            db,
            conversation.id,
            context,
            resume,
            pending_interrupts,
            commit_policy_snapshot=not web_resume,
        )
    except ConflictError as exc:
        raise ResumeRefused(
            code=exc.code,
            message=exc.message,
            status_code=exc.status,
        ) from exc
    consented_tools = await apply_session_consent_decisions(
        db,
        SessionConsentTarget(conversation.id, context),
        SessionConsentPayload(resume, pending_interrupts),
    )
    await db.commit()
    await chat_service.require_executable_conversation(db, conversation.id, context)
    restricted = bool((parent_run.metadata_json or {}).get("goal_followup_input_id"))
    origin = await origin_run_path(db, parent_run)
    from app.authz.connection_pins import pinned_profiles

    with (
        pinned_profiles(parent_run.metadata_json),
        connections_strict(await left_out_by(db, parent_run.id)),
    ):
        cfg = await resolve_agent_context(
            db,
            conversation.id,
            user,
            context=context,
            contract_chat=parent_run.execution_contract_version == 1,
            routed_model_id=await routed_model_id(db, parent_run.id),
            include_subagents=not restricted,
            run_path=origin,
        )
    cfg.run_path = origin
    await adapt_workflow_resume(db, parent_run, cfg)
    await db.commit()
    from app.services import conversation_run_queue_worker

    handed = await requires_task_worker(
        db, conversation.id, conversation.source
    ) or await runs_on_worker(
        conversation_run_queue_worker._session_factory()  # noqa: SLF001
    )

    try:
        if web_resume:
            if handed:
                await prepare_delivery_key(db, context)
            await chat_service.require_executable_conversation(db, conversation.id, context)
            await require_unprotected_resume(db, conversation, context, parent_run)
        await guard_resume(db, context, parent_run, resume)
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
                interrupt_id=(
                    parent_run.interrupt_id
                    if pending_interrupts and parent_run.interrupt_id
                    else run_interrupt_id
                ),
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
        await claim_resume(
            db,
            parent_run_id=parent_run.id,
            responses=input_payload,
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
        resumed = await conversation_run_service.get_run_for_user(
            db, conversation_id=conversation.id, run_id=run_id, context=context
        )
        if resumed is None:
            raise RuntimeError("accepted conversation run was not persisted")
        await store_respond(db, context, resumed, params=params)
        await enqueue_stored_run(db, context, run_id)
    await db.commit()

    if not handed:
        with admitted_resume(run_id, cfg, input_payload, parent=parent_run.id):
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
