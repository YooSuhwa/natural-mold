"""Start, look at, redirect and stop the background work of one conversation."""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from typing import Final

from fastapi import HTTPException
from pydantic import ValidationError
from sqlalchemy import Select, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.agent_runtime.runtime_config import AsyncSubagentTarget
from app.authz.conversation_scope import load_private_conversation
from app.authz.execution_lock_cursor import LockClass
from app.authz.org_context import OrgContext
from app.authz.organization_execution_gateway import lock_query
from app.authz.scoping import private_scope_predicate
from app.conversation_runs import site
from app.conversation_runs.inbox import AgentInput, InboxReceipt, admit_inbox_post
from app.conversation_runs.jobs import enqueue_run
from app.database import async_session, platform_sessions
from app.exceptions import AppError
from app.models.conversation import Conversation
from app.models.conversation_run import ConversationRun
from app.models.conversation_run_input import ConversationRunInput
from app.models.conversation_run_steer import ConversationRunSteer
from app.models.independent_chat_job import IndependentChatJob
from app.schemas.independent_chat_job import IndependentJobCreate, IndependentJobOut
from app.services.conversation_run_queue_persistence import InputSender
from app.services.conversation_run_state import request_cancel_run
from app.services.conversation_run_steers import lock_steer_conversation
from app.services.independent_job_cancellation import request_job_cancellation
from app.services.independent_job_runs import (
    current_job_run,
    describe_readable_jobs,
    reached_open_task_limit,
)
from app.services.independent_jobs import AgentStart, accept_independent_job

# What the agent is told a task is doing, in the words its tools use.
TASK_STATUS: Final = {
    "queued": "pending",
    "running": "running",
    "canceling": "running",
    "waiting_for_approval": "waiting",
    "completed": "success",
    "failed": "error",
    "needs_review": "error",
    "canceled": "cancelled",
}
_TASK_NAMESPACE: Final = uuid.UUID("0b0d6a7e-52a4-4a55-93a3-3f1f0d7d7b3c")


class TaskRefused(Exception):
    """The agent asked for something it may not have; the message is for the agent."""


@dataclass(frozen=True, slots=True)
class TaskScope:
    """The parent conversation and the run of it that is calling."""

    context: OrgContext
    conversation_id: uuid.UUID
    run_id: uuid.UUID


@dataclass(frozen=True, slots=True)
class TaskView:
    job: IndependentChatJob
    out: IndependentJobOut

    @property
    def status(self) -> str:
        if self.job.timed_out_at is not None and self.out.status == "canceled":
            return "timeout"
        return TASK_STATUS[self.out.status]


def request_id(run_id: uuid.UUID, tool_call_id: str) -> uuid.UUID:
    """One task per tool call: the same call repeated is the task it already started."""
    return uuid.uuid5(_TASK_NAMESPACE, f"{run_id}:{tool_call_id}")


async def handed() -> bool:
    """A run worker will start what is accepted now; otherwise the API's recovery does."""
    if site.serving_runs():
        return True
    sessions = platform_sessions("conversation_run.queue", maker=async_session)
    return await site.runs_on_worker(sessions)


async def _parent(db: AsyncSession, scope: TaskScope) -> Conversation:
    conversation = await load_private_conversation(db, scope.conversation_id, scope.context)
    if conversation is None:
        raise TaskRefused("This conversation can no longer start background tasks.")
    return conversation


def _agent_jobs(scope: TaskScope) -> Select[tuple[IndependentChatJob]]:
    return select(IndependentChatJob).where(
        private_scope_predicate(IndependentChatJob, scope.context),
        IndependentChatJob.parent_conversation_id == scope.conversation_id,
        IndependentChatJob.origin == "agent",
    )


async def _views(
    db: AsyncSession, scope: TaskScope, task_id: uuid.UUID | None = None, *, lock: bool = False
) -> list[TaskView]:
    """The tasks this conversation's agent started, oldest first, the caller may still read."""
    query = _agent_jobs(scope).order_by(IndependentChatJob.created_at, IndependentChatJob.id)
    if task_id is not None:
        query = query.where(IndependentChatJob.id == task_id)
    if lock:
        query = query.with_for_update()
    jobs = list(await db.scalars(query.execution_options(populate_existing=True)))
    described = {out.id: out for out in await describe_readable_jobs(db, jobs, scope.context)}
    return [TaskView(job, described[job.id]) for job in jobs if job.id in described]


async def list_tasks(db: AsyncSession, scope: TaskScope) -> list[TaskView]:
    return await _views(db, scope)


async def get_task(
    db: AsyncSession, scope: TaskScope, task_id: uuid.UUID, *, lock: bool = False
) -> TaskView:
    found = await _views(db, scope, task_id, lock=lock)
    if not found:
        raise TaskRefused("No such task. Use list_async_tasks to see the tasks you started.")
    return found[0]


async def start_task(
    db: AsyncSession,
    scope: TaskScope,
    target: AsyncSubagentTarget,
    description: str,
    tool_call_id: str,
) -> tuple[TaskView, bool]:
    """Accept the task and hand its run to the workers, in the caller's transaction.

    Returns the task and whether this call created it.
    """
    description = description.strip()
    if not description:
        raise TaskRefused("The task description is empty.")
    parent = await _parent(db, scope)
    key = request_id(scope.run_id, tool_call_id)
    try:
        accepted = await accept_independent_job(
            db,
            parent,
            scope.run_id,
            IndependentJobCreate(
                request_id=key, target_id=uuid.UUID(target.agent_id), instruction=description
            ),
            scope.context,
            started_by=AgentStart(tool_call_id, target.notify_parent, target.update_strategy),
        )
    except (AppError, HTTPException) as refused:
        status = refused.status if isinstance(refused, AppError) else refused.status_code
        if status >= 500:
            raise
        if isinstance(refused, AppError) and refused.code == "async_task_limit":
            raise TaskRefused(refused.message) from refused
        raise TaskRefused("This subagent cannot be started in the background now.") from refused
    except ValidationError as invalid:
        raise TaskRefused("The task description is too long or not text.") from invalid
    if accepted.input_id is not None:
        # Nobody was asked before this hand-off (unless a policy said so): it is recorded
        # like the work a user starts from the chat screen.
        await _audit_start(db, scope, parent, accepted.job)
        await enqueue_run(
            db, scope.context, run_id=accepted.job.child_run_id, input_id=accepted.input_id
        )
    await db.flush()
    return await get_task(db, scope, accepted.job.id), accepted.input_id is not None


async def _audit_start(
    db: AsyncSession, scope: TaskScope, parent: Conversation, job: IndependentChatJob
) -> None:
    from app.dependencies import CurrentUser
    from app.models.user import User
    from app.services.conversation_audit_service import record_conversation_audit

    owner = await db.get(User, scope.context.user_id)
    if owner is None:
        return
    await record_conversation_audit(
        db,
        user=CurrentUser(id=owner.id, email=owner.email, name=owner.name),
        request=None,
        action="conversation.independent_job_create",
        conversation_id=parent.id,
        agent_id=parent.agent_id,
        metadata={
            "job_id": str(job.id),
            "parent_run_id": str(scope.run_id),
            "origin": "agent",
            "tool_call_id": job.tool_call_id,
            "child_agent_id": str(job.child_agent_id),
        },
    )


async def waits_for_turn(db: AsyncSession, scope: TaskScope, view: TaskView) -> bool:
    """The task is accepted and starts once one of the tasks working now ends."""
    from app.async_tasks.slots import waiting_runs

    if view.out.status != "queued":
        return False
    return bool(await waiting_runs(db, scope.context, [view.out.child_run_id]))


async def _opens_again(
    db: AsyncSession, scope: TaskScope, job: IndependentChatJob, key: str
) -> bool:
    """Whether this follow-up is what makes a finished task unfinished again.

    Not when the same call already sent it, and not when an earlier follow-up still waits
    for its run (the task counts as unfinished since then).
    """
    for model in (ConversationRunInput, ConversationRunSteer):
        sent = await db.scalar(
            select(model.id).where(
                model.conversation_id == job.child_conversation_id,
                model.source == "parent_instruction",
                model.delivery_key == key,
                model.user_id == scope.context.user_id,
            )
        )
        if sent is not None:
            return False
    waiting = await db.scalar(
        select(ConversationRunInput.id)
        .where(
            ConversationRunInput.conversation_id == job.child_conversation_id,
            ConversationRunInput.sender_task_id == job.id,
            ConversationRunInput.source == "parent_instruction",
            ConversationRunInput.status == "pending",
        )
        .limit(1)
    )
    return waiting is None


async def update_task(
    db: AsyncSession, scope: TaskScope, task_id: uuid.UUID, message: str, tool_call_id: str
) -> tuple[TaskView, InboxReceipt, uuid.UUID | None]:
    """Give the task a follow-up. Returns the run to stop here, when one was interrupted.

    While the subagent works, ``enqueue`` hands the follow-up to it at its next model call
    and ``interrupt`` stops it and starts over with the follow-up. A subagent that waits
    for the user's approval keeps the follow-up until that decision: its approval request
    is never dropped for a follow-up.
    """
    message = message.strip()
    if not message:
        raise TaskRefused("The follow-up message is empty.")
    stopped: uuid.UUID | None = None
    try:
        child_id = await db.scalar(
            _agent_jobs(scope)
            .where(IndependentChatJob.id == task_id)
            .with_only_columns(IndependentChatJob.child_conversation_id)
        )
        if child_id is None:
            raise TaskRefused("No such task. Use list_async_tasks to see the tasks you started.")
        # Both delivery and updates need the lifecycle locks and the job row.
        # Take the target conversation's execution proof before serializing the job.
        await lock_steer_conversation(db, child_id, scope.context, job_child=True)
        view = await get_task(db, scope, task_id, lock=True)
        job = view.job
        if job.cancel_requested_at or job.timed_out_at or view.status in ("cancelled", "timeout"):
            raise TaskRefused("This task was stopped. Start a new task instead.")
        key = f"{scope.run_id}:{tool_call_id}"
        if view.status in ("success", "error") and await _opens_again(db, scope, job, key):
            # A follow-up opens a finished task again, which counts like a new one.
            opened = await reached_open_task_limit(db, scope.conversation_id, scope.context)
            if opened is not None:
                raise TaskRefused(
                    f"{opened} tasks are unfinished, which is the limit. The follow-up was "
                    "not sent. Wait for results or cancel a task first."
                )
        receipt = await admit_inbox_post(
            db,
            AgentInput(
                conversation_id=job.child_conversation_id,
                context=scope.context,
                source="parent_instruction",
                text=message,
                delivery_key=key,
                sender=InputSender(scope.conversation_id, scope.run_id, job.id),
            ),
        )
    except (AppError, HTTPException) as refused:
        status = refused.status if isinstance(refused, AppError) else refused.status_code
        if status >= 500:
            raise
        raise TaskRefused("The subagent cannot be given a follow-up now.") from refused
    # Only for the call that recorded it: a repeated call must not stop the run that
    # already took the follow-up.
    interrupts = job.update_strategy == "interrupt" and receipt.created
    if interrupts and receipt.placement == "running":
        # The working run is stopped; the follow-up it was just given becomes the input
        # of the run that starts once the stop is settled.
        current = await current_job_run(db, job, scope.context)
        run = current and await lock_query(
            db,
            LockClass.RUN,
            select(ConversationRun).where(ConversationRun.id == current.id).with_for_update(),
        )
        if run is not None and run.is_active and run.status in ("queued", "running"):
            await request_cancel_run(db, run, reason="stop")
            stopped = run.id
    # Open again: the end of what this follow-up leads to has to be settled.
    if receipt.created:
        job.result_owed = True
    await db.flush()
    return view, receipt, stopped


async def cancel_task(
    db: AsyncSession, scope: TaskScope, task_id: uuid.UUID
) -> tuple[TaskView, uuid.UUID | None]:
    view = await get_task(db, scope, task_id, lock=True)
    stopped = await request_job_cancellation(db, view.job, scope.context)
    await db.flush()
    return await get_task(db, scope, task_id), stopped


async def after_update(
    child_conversation_id: uuid.UUID, receipt: InboxReceipt, stopped: uuid.UUID | None
) -> None:
    """After the commit: stop the interrupted run here, start what was queued."""
    await after_cancel(stopped)
    if receipt.placement == "next_run":
        from app.services.conversation_run_queue_worker import dispatch_next_for_conversation

        # A run worker leaves the start to the API's queue recovery.
        await dispatch_next_for_conversation(child_conversation_id)


async def after_cancel(stopped: uuid.UUID | None) -> None:
    """A run of this process stops at once; one elsewhere sees the stored request."""
    if stopped is not None:
        from app.services.conversation_run_worker import get_run_task_registry

        get_run_task_registry().request_cancel(stopped, reason="stop")
