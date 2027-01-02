"""Accept one independently owned child run and its durable launch input atomically."""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from uuid import UUID, uuid4

from fastapi import HTTPException
from sqlalchemy import or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.agent_runtime.identity import AgentRunSource
from app.async_tasks.targets import prepared_target_ids
from app.authz.independent_job_authority import (
    authorize_independent_target,
    list_independent_targets,
)
from app.authz.org_context import OrgContext
from app.authz.scoping import private_scope_predicate
from app.config import settings
from app.conversation_runs.inbox import StartedInput, admit_inbox_post
from app.error_codes import conversation_not_found, resume_not_found
from app.exceptions import AppError
from app.feature_settings import (
    AGENTS_ASYNC_SUBAGENTS,
    ASYNC_USER_STARTED,
    decide,
    load_stored,
)
from app.models.conversation import Conversation
from app.models.conversation_run import ConversationRun
from app.models.independent_chat_job import IndependentChatJob
from app.schemas.independent_chat_job import (
    IndependentJobCreate,
    IndependentJobsOut,
    IndependentTargetOut,
)
from app.services import chat_service, conversation_run_service
from app.services.agent_execution_acceptance import OwnedExecutionRequest, admit_chat_execution
from app.services.conversation_run_queue_persistence import InputSender
from app.services.independent_job_runs import (
    can_read_independent_child_conversation,
    describe_readable_jobs,
    reached_open_task_limit,
)
from app.services.prepared_run_decisions import predecided_run


@dataclass(frozen=True, slots=True)
class AcceptedJob:
    job: IndependentChatJob
    input_id: UUID | None


@dataclass(frozen=True, slots=True)
class AgentStart:
    """The parent agent's own request (``start_async_task``), instead of the user's."""

    tool_call_id: str
    notify_parent: bool = True
    update_strategy: str = "enqueue"


def independent_jobs_available() -> bool:
    """The installation's emergency stop; who may use the work is ``jobs_allowed``.

    Notices of finished work have their own stop and are no condition of the work.
    """
    return settings.independent_chat_jobs_enabled


async def jobs_allowed(db: AsyncSession, context: OrgContext, *, user_started: bool) -> bool:
    """Whether this user's organization allows work that runs apart from its conversation."""
    stored = await load_stored(db, context)
    if decide(AGENTS_ASYNC_SUBAGENTS, stored).value is not True:
        return False
    return not user_started or decide(ASYNC_USER_STARTED, stored).value is True


async def owned_run(
    db: AsyncSession,
    conversation_id: UUID,
    run_id: UUID,
    context: OrgContext,
    *,
    lock: bool = False,
) -> ConversationRun:
    run = await conversation_run_service.get_run_for_user(
        db,
        conversation_id=conversation_id,
        run_id=run_id,
        context=context,
        for_update=lock,
    )
    if run is None or run.tenant_id != context.tenant_id or run.org_id != context.org_id:
        raise resume_not_found()
    return run


async def accept_independent_job(
    db: AsyncSession,
    parent: Conversation,
    run_id: UUID,
    data: IndependentJobCreate,
    context: OrgContext,
    *,
    started_by: AgentStart | None = None,
) -> AcceptedJob:
    if parent.source == "independent_job":
        raise HTTPException(409, "Independent jobs cannot delegate another independent job")
    if not parent.agent_id or parent.source not in {"ui", "draft"} or parent.side_chat_parent_id:
        raise conversation_not_found()
    run = await owned_run(db, parent.id, run_id, context)
    if run.agent_id != parent.agent_id or run.run_source != "CHAT":
        raise resume_not_found()
    replay = await _find_replayed_job(db, run.id, data, context)
    if replay is not None:
        if not await can_read_independent_child_conversation(
            db, conversation_id=replay.child_conversation_id, context=context
        ):
            raise resume_not_found()
        return AcceptedJob(replay, None)
    if not await jobs_allowed(db, context, user_started=started_by is None):
        raise HTTPException(409, "Independent jobs are disabled")
    async with predecided_run(
        context, data.target_id, source=AgentRunSource.CHAT, caller_user_id=context.user_id
    ):
        return await _accept_authorized_job(db, parent, run, data, context, started_by)


async def _accept_authorized_job(
    db: AsyncSession,
    parent: Conversation,
    run: ConversationRun,
    data: IndependentJobCreate,
    context: OrgContext,
    started_by: AgentStart | None,
) -> AcceptedJob:
    from app.services.moldy_context import is_main_execution

    if await is_main_execution(db, context, parent.id):
        raise conversation_not_found()
    _, capability_sha256 = await authorize_independent_target(db, run, context, data.target_id)
    run = await owned_run(db, parent.id, run.id, context, lock=True)
    await db.refresh(run, ["status"])
    replay = await _find_replayed_job(db, run.id, data, context)
    if replay is not None:
        return AcceptedJob(replay, None)
    if run.status not in {"running", "completed", "interrupted"}:
        raise HTTPException(409, "Parent run cannot start an independent job")
    if started_by is not None:
        if not await prepared_target_ids(db, context, (data.target_id,)):
            raise AppError(
                "independent_job_unsupported_agent",
                "이 에이전트의 모델 또는 실행 설정은 백그라운드 작업을 지원하지 않습니다",
                status=409,
            )
        opened = await reached_open_task_limit(db, parent.id, context)
        if opened is not None:
            raise AppError(
                "async_task_limit",
                f"{opened} tasks are unfinished (working, waiting their turn or waiting "
                "for the user's approval), which is the limit. This task was not "
                "accepted. Wait for results or cancel a task before starting another.",
                status=409,
            )
    if data.source_child_task_id is not None:
        from app.services.independent_job_source import require_source_task

        await require_source_task(db, data.source_child_task_id, run, data.target_id, context)
    return await persist_authorized_job(
        db, parent, run, data, context, started_by, capability_sha256
    )


async def persist_authorized_job(
    db: AsyncSession,
    parent: Conversation,
    run: ConversationRun,
    data: IndependentJobCreate,
    context: OrgContext,
    started_by: AgentStart | None,
    capability_sha256: str,
) -> AcceptedJob:
    from app.conversation_gate.ingress import admit_input
    from app.conversation_gate.policy import GateScope, Sender, current_web_ingress_policy

    sender: Sender = "agent" if started_by else "user"
    checked, proof = await admit_input(
        await current_web_ingress_policy(db, context.tenant_id),
        GateScope.from_context(context, parent.id, "input", "independent_job", sender=sender),
        {"instruction": data.instruction},
    )
    from app.conversation_gate.observations import record_input

    await record_input(db, proof)
    instruction = checked["instruction"]
    child = await chat_service.create_conversation(
        db,
        data.target_id,
        chat_service.conversation_title_from_content(instruction),
        context=context,
        source="independent_job",
    )
    job_id = uuid4()
    accepted = await admit_chat_execution(
        db,
        OwnedExecutionRequest(
            conversation_id=child.id,
            root_agent_id=data.target_id,
            context=context,
            source="chat",
            run_source="start",
            input_preview=instruction,
            sender=sender,
        ),
    )
    child_run = await db.get(ConversationRun, accepted.run_id)
    if child_run is None:
        raise RuntimeError("Newly accepted child run disappeared")
    job = IndependentChatJob(
        id=job_id,
        user_id=context.user_id,
        tenant_id=context.tenant_id,
        org_id=context.org_id,
        parent_conversation_id=parent.id,
        parent_run_id=run.id,
        parent_agent_id=parent.agent_id,
        child_agent_id=data.target_id,
        child_conversation_id=child.id,
        child_run_id=child_run.id,
        request_id=data.request_id,
        source_child_task_id=data.source_child_task_id,
        request_digest=_request_digest(data),
        capability_sha256=capability_sha256,
        origin="agent" if started_by else "user",
        tool_call_id=started_by.tool_call_id if started_by else None,
        notify_parent=bool(started_by and started_by.notify_parent),
        update_strategy=started_by.update_strategy if started_by else "enqueue",
        result_owed=started_by is not None,
    )
    db.add(job)
    stored = await admit_inbox_post(
        db,
        StartedInput(
            run=child_run,
            context=context,
            client_request_id=str(job_id),
            attachment_ids=[],
            input_payload={
                "messages": [{"role": "user", "content": instruction, "id": str(data.request_id)}]
            },
            sender=InputSender(parent.id, run.id, job_id) if started_by else None,
        ),
    )
    from app.team.independent import register_job

    await register_job(db, context, run, job, child_run, stored.queued)
    return AcceptedJob(job, stored.queued.id)


def _request_digest(data: IndependentJobCreate) -> str:
    return hashlib.sha256(
        json.dumps(
            [
                str(data.target_id),
                data.instruction,
                str(data.source_child_task_id) if data.source_child_task_id else None,
            ],
            ensure_ascii=False,
            separators=(",", ":"),
        ).encode()
    ).hexdigest()


async def _find_replayed_job(
    db: AsyncSession, run_id: UUID, data: IndependentJobCreate, context: OrgContext
) -> IndependentChatJob | None:
    keys = [IndependentChatJob.request_id == data.request_id]
    if data.source_child_task_id is not None:
        keys.append(IndependentChatJob.source_child_task_id == data.source_child_task_id)
    existing = (
        await db.scalars(
            select(IndependentChatJob).where(
                private_scope_predicate(IndependentChatJob, context),
                IndependentChatJob.parent_run_id == run_id,
                or_(*keys),
            )
        )
    ).all()
    if existing:
        if len(existing) != 1 or existing[0].request_digest != _request_digest(data):
            raise HTTPException(409, "Request identifier already belongs to different work")
        return existing[0]

    return None


async def list_independent_jobs(
    db: AsyncSession,
    conversation: Conversation,
    context: OrgContext,
    run_id: UUID | None,
) -> IndependentJobsOut:
    jobs = await db.scalars(
        select(IndependentChatJob)
        .where(
            private_scope_predicate(IndependentChatJob, context),
            or_(
                IndependentChatJob.parent_conversation_id == conversation.id,
                IndependentChatJob.child_conversation_id == conversation.id,
            ),
        )
        .order_by(IndependentChatJob.created_at.desc(), IndependentChatJob.id)
    )
    result = IndependentJobsOut(enabled=await jobs_allowed(db, context, user_started=True))
    for view in await describe_readable_jobs(db, jobs.all(), context, screen=True):
        if view.child_conversation_id == conversation.id:
            result.parent_job = view
        else:
            result.jobs.append(view)
    if (
        run_id
        and result.enabled
        and conversation.source in {"ui", "draft"}
        and not conversation.side_chat_parent_id
    ):
        run = await owned_run(db, conversation.id, run_id, context)
        if run.status in {"running", "completed", "interrupted"} and run.run_source == "CHAT":
            result.targets = [
                IndependentTargetOut(id=a.id, name=a.name)
                for a in await list_independent_targets(db, run, context)
            ]
    return result
