from __future__ import annotations

import logging
import uuid

from fastapi import HTTPException
from sqlalchemy import Select, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.agent_runtime.executor import (
    execute_agent_stream,
    execute_agent_stream_langgraph,
    resume_agent_stream,
    resume_agent_stream_langgraph,
)
from app.agent_runtime.runtime_config import AgentConfig
from app.authz.agent_execution_scope import AgentExecutionTarget, load_agent_tree_for_execution
from app.authz.conversation_input_scope import conversation_input_parent
from app.authz.conversation_scope import resolve_conversation_actor
from app.authz.room_execution_scope import room_context_for_input
from app.authz.run_decisions import fresh_run_decision_scope
from app.authz.scoping import private_parent_scoped
from app.conversation_runs.jobs import enqueue_run, protected_job_type, room_job_type
from app.conversation_runs.room_controls import ROOM_CONTROL_METADATA_KEY, verified_control_version
from app.conversation_runs.site import (
    CHAT_JOBS,
    RUN_JOB,
    runs_on_worker,
    serving_runs,
)
from app.conversation_runs.sources import PARENT_INSTRUCTION
from app.database import SessionTenant, platform_session, platform_sessions, tenant_session
from app.database import async_session as database_session
from app.exceptions import AppError
from app.guardrails.pinning import ADMISSION_METADATA_KEY
from app.models.conversation import ROOM_SOURCE, Conversation
from app.models.conversation_run import ConversationRun
from app.models.conversation_run_input import ConversationRunInput
from app.models.user import User
from app.services import conversation_run_queue_service, conversation_run_service
from app.services import conversation_run_queue_worker_metadata as metadata
from app.services.chat_resource_context_integration import (
    reauthorize_resource_context_payload,
)
from app.services.chat_resource_context_sources import ResourceContextScope
from app.services.conversation_run_cancellation_recovery import (
    finalize_workerless_cancel_before_start,
)
from app.services.conversation_run_queue_launch import _fail_claimed_input, launch_claimed_input
from app.services.conversation_run_queue_recovery import recover_conversation_queue
from app.services.conversation_run_worker import (
    RunTaskAlreadyRegisteredError,
    get_run_task_registry,
    start_conversation_run,
)
from app.services.conversation_stream_service import resolve_agent_context
from app.services.room_queue_binding import pending_room_input

async_session = None
logger = logging.getLogger(__name__)


def _session_factory():
    """Platform by design: the restart recovery sweep lists every company's queue rows."""
    return platform_sessions("conversation_run.queue", maker=async_session or database_session)


async def _company_of(query: Select[tuple[uuid.UUID, uuid.UUID]]) -> SessionTenant | None:
    """I-06: one platform read of a queue row's (company, owner) before its tenant session."""
    async with platform_session(
        "conversation_run.queue", maker=async_session or database_session
    ) as db:
        owner = (await db.execute(query)).one_or_none()
    return None if owner is None else SessionTenant(owner.tenant_id, owner.user_id)


async def _input_company(input_id: uuid.UUID) -> SessionTenant | None:
    return await _company_of(
        select(Conversation.tenant_id, Conversation.user_id)
        .join(ConversationRunInput, ConversationRunInput.conversation_id == Conversation.id)
        .where(ConversationRunInput.id == input_id)
    )


def _company_session(scope: SessionTenant):
    return tenant_session(scope, maker=async_session or database_session)


async def dispatch_next_for_conversation(
    conversation_id: uuid.UUID,
) -> ConversationRunInput | None:
    """Claim, commit, then launch the next input for one conversation."""
    # Only an API process admits new runs. A worker may still be draining jobs from
    # before a rollback and cannot know the API's current routing setting. Its pending
    # successor stays in the inbox for the API's five-second queue recovery.
    if serving_runs():
        return None
    scope = await _company_of(
        select(Conversation.tenant_id, Conversation.user_id).where(
            Conversation.id == conversation_id
        )
    )
    if scope is None:
        return None
    owner_id = scope.user_id
    assert owner_id is not None  # noqa: S101 - conversations always have an owner
    platform = _session_factory()
    worker_available = {name: await runs_on_worker(platform, name) for name in CHAT_JOBS}
    async with _company_session(scope) as db:
        source = await db.scalar(
            select(Conversation.source).where(Conversation.id == conversation_id)
        )
        room_input_id = None
        if source == ROOM_SOURCE:
            room_input_id = await pending_room_input(db, conversation_id)
            if room_input_id is None:
                return None
        try:
            context = (
                await room_context_for_input(db, room_input_id, conversation_id=conversation_id)
                if room_input_id is not None
                else await resolve_conversation_actor(db, conversation_id, owner_id)
            )
        except (AppError, HTTPException) as exc:
            if room_input_id is not None:
                await _room_claim_denied(db, room_input_id, exc)
                return None
            if not isinstance(exc, AppError):
                raise
            from app.services.conversation_goal_worker import stop_reservations_on_denial

            if await stop_reservations_on_denial(db, conversation_id, scope, exc):
                await db.commit()
            return None
        try:
            with fresh_run_decision_scope():
                claimed = await conversation_run_queue_service.claim_next_input(
                    db,
                    conversation_id=conversation_id,
                    context=context,
                )
        except (AppError, HTTPException) as exc:
            if room_input_id is not None:
                await _room_claim_denied(db, room_input_id, exc)
                return None
            # The conversation stopped being executable (e.g. its organization was archived
            # while the previous run finished): nothing to dispatch, not a teardown error.
            if not isinstance(exc, HTTPException) or exc.status_code != 404:
                raise
            return None
        if claimed is None:
            # A paused queue or a held branch rollover is durable even without a new run.
            await db.commit()
            return None
        input_id = claimed.input.id
        protected = ADMISSION_METADATA_KEY in (claimed.run.metadata_json or {})
        job_type = (
            protected_job_type(claimed.input.admission_detector_version) if protected else RUN_JOB
        )
        if source == ROOM_SOURCE:
            snapshot = claimed.input.admission_policy_snapshot or {}
            run_metadata = claimed.run.metadata_json or {}
            job_type = room_job_type(
                claimed.input.admission_detector_version,
                room_text=snapshot.get("surface") == "room_text",
                control_version=verified_control_version(
                    run_metadata.get(ROOM_CONTROL_METADATA_KEY),
                    present=ROOM_CONTROL_METADATA_KEY in run_metadata,
                ),
            )
        handed = worker_available[job_type]
        # Only an agent-started task can receive a parent instruction.
        handed = handed or claimed.input.source == PARENT_INSTRUCTION
        if handed:
            # The run and its job commit together: a worker starts it, never this process.
            await enqueue_run(db, context, run_id=claimed.run.id, input_id=input_id)
        await db.commit()
    if not handed:
        await launch_claimed_input(input_id)
    return claimed.input


async def _room_claim_denied(
    db: AsyncSession, input_id: uuid.UUID, denial: AppError | HTTPException
) -> None:
    from app.services.room_input_denial import settle_room_queue_denial

    # A budget decision can follow insertion of the physical run. Discard the whole
    # claim before recording the result against the independent, committed delivery.
    await db.rollback()
    await settle_room_queue_denial(db, input_id, denial)
    await db.commit()


__all__ = ["dispatch_next_for_conversation", "launch_claimed_input", "recover_conversation_queue"]
__all__ += ["AgentConfig", "AgentExecutionTarget", "AppError", "ConversationRun", "HTTPException"]
__all__ += ["ConversationRunInput", "ResourceContextScope", "RunTaskAlreadyRegisteredError", "User"]
__all__ += ["_fail_claimed_input", "conversation_input_parent", "conversation_run_service"]
__all__ += ["execute_agent_stream_langgraph", "finalize_workerless_cancel_before_start"]
__all__ += ["get_run_task_registry", "load_agent_tree_for_execution", "metadata"]
__all__ += ["private_parent_scoped", "reauthorize_resource_context_payload"]
__all__ += ["resolve_agent_context", "resume_agent_stream_langgraph", "start_conversation_run"]
__all__ += ["execute_agent_stream", "resume_agent_stream"]
