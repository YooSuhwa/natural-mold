"""Give a finished task's result to the conversation that started it, once.

A task the agent started is open (``result_owed``) until the end of its current run has
been settled. When that run has ended, its result is recorded in the parent's inbox,
unless the subagent is set to leave only a notice, and the task is closed in the same
transaction. The inbox takes one delivery per task, run and outcome, so
a delivery repeated after a crash changes nothing.

Two callers: the worker that ends the child run (right after its terminal commit), and the
API's queue recovery, which finds what a stopped worker left and what ended on another
path (a stale run, a cancellation settled without a worker).
"""

from __future__ import annotations

import logging
import uuid
from datetime import UTC, datetime, timedelta
from typing import Final

from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.authz.execution_lock_cursor import LockClass
from app.authz.org_context import OrgContext
from app.authz.organization_execution_gateway import lock_query
from app.authz.scoping import private_scope_predicate
from app.config import settings
from app.conversation_runs.inbox import AgentInput, InboxReceipt, post_to_inbox
from app.conversation_runs.sources import PARENT_INSTRUCTION
from app.database import async_session, platform_session, tenant_session
from app.exceptions import AppError
from app.feature_settings import ASYNC_MAX_MINUTES, effective_limit
from app.models.conversation import Conversation
from app.models.conversation_run import ConversationRun
from app.models.conversation_run_input import ConversationRunInput
from app.models.conversation_run_steer import ConversationRunSteer
from app.models.independent_chat_job import IndependentChatJob
from app.services.conversation_run_queue_persistence import InputSender
from app.services.conversation_run_state import request_cancel_run
from app.services.independent_job_cancellation import drop_follow_ups
from app.services.independent_job_runs import current_job_run

logger = logging.getLogger(__name__)
_ENDED: Final = {
    "completed": "success",
    "canceled": "cancelled",
    "failed": "error",
    "stale": "error",
}
_NO_ANSWER: Final = "(The subagent finished without a final answer.)"
_SCAN: Final = 256


async def task_answer(db: AsyncSession, job: IndependentChatJob, context: OrgContext) -> str:
    """The subagent's final answer as its parent may read it (projected, masked)."""
    from app.approvals.api_runs import final_answer
    from app.services.chat.secrets import collect_conversation_secret_values

    child = await db.get(Conversation, job.child_conversation_id)
    if child is None:
        return _NO_ANSWER
    secrets = await collect_conversation_secret_values(db, child, context)
    return (await final_answer(db, context, child.id, secrets)).strip() or _NO_ANSWER


async def _follow_up_waiting(db: AsyncSession, job: IndependentChatJob) -> bool:
    """A follow-up the ended run never took: its result is not that follow-up's answer."""
    queued = await db.scalar(
        select(ConversationRunInput.id)
        .where(
            ConversationRunInput.conversation_id == job.child_conversation_id,
            ConversationRunInput.sender_task_id == job.id,
            ConversationRunInput.status == "pending",
        )
        .limit(1)
    )
    if queued is not None:
        return True
    given = await db.scalar(
        select(ConversationRunSteer.id)
        .where(
            ConversationRunSteer.conversation_id == job.child_conversation_id,
            ConversationRunSteer.source == PARENT_INSTRUCTION,
            ConversationRunSteer.sender_task_id == job.id,
            ConversationRunSteer.status.in_(("pending", "held")),
        )
        .limit(1)
    )
    return given is not None


async def deliver_result(
    db: AsyncSession, job: IndependentChatJob, context: OrgContext
) -> InboxReceipt | None:
    """Record the end of the task's current run for its parent. The caller commits.

    The task row is not locked here: the parent conversation is locked first (by the
    inbox), as stopping a parent with its tasks does, and the inbox takes one delivery per
    task, run and outcome whoever else is delivering.
    """
    if not job.result_owed:
        return None
    if job.cancel_requested_at is not None and job.timed_out_at is None:
        # Stopped by the user or by the agent itself: there is nothing to report.
        job.result_owed = False
        await db.flush()
        return None
    run = await current_job_run(db, job, context)
    if run is None or run.is_active or run.status not in _ENDED:
        return None  # still working, or waiting for the user's approval
    # A follow-up the ended run never took starts another run: the task stays open for
    # that run's end, and this result is not presented as the follow-up's answer.
    follow_up = await _follow_up_waiting(db, job)
    receipt: InboxReceipt | None = None
    if job.notify_parent and run.id != job.result_delivered_run_id:
        # A run that finished before the stop reached it is reported as it ended.
        timed_out = job.timed_out_at is not None and run.status == "canceled"
        status = "timeout" if timed_out else _ENDED[run.status]
        if status == "success":
            text = await task_answer(db, job, context)
        elif status == "timeout":
            text = "The task ran longer than allowed and was stopped."
        elif status == "cancelled":
            text = "The task's run was cancelled before it finished."
        else:
            text = f"The subagent's run failed ({run.error_code or 'error'})."
        name = await db.scalar(
            select(Conversation.agent_name_snapshot).where(
                Conversation.id == job.child_conversation_id
            )
        )
        details = {"task-id": str(job.id), "agent-name": name or "subagent", "status": status}
        if follow_up:
            details["superseded"] = "yes"
        try:
            receipt = await post_to_inbox(
                db,
                AgentInput(
                    conversation_id=job.parent_conversation_id,
                    context=context,
                    source="subagent_result",
                    text=text,
                    delivery_key=f"{job.id}:{run.id}:{status}",
                    sender=InputSender(job.child_conversation_id, run.id, job.id),
                    details=details,
                ),
            )
        except (AppError, HTTPException) as refused:
            code = refused.status if isinstance(refused, AppError) else refused.status_code
            if code >= 500:
                raise
            # The parent can no longer be given anything (deleted, or its owner lost the
            # agent). The user's notice of the finished work is left by the job itself.
            logger.info("task result not deliverable job_id=%s status=%s", job.id, code)
    job.result_owed = follow_up
    job.result_delivered_run_id = run.id
    await db.flush()
    return receipt


async def deliver_job_result(job_id: uuid.UUID, context: OrgContext) -> None:
    """Deliver in its own transaction, then let the parent's queue start what it became."""
    async with tenant_session(context, maker=async_session) as db:
        job = await db.scalar(
            select(IndependentChatJob)
            .where(
                IndependentChatJob.id == job_id,
                IndependentChatJob.result_owed,
                private_scope_predicate(IndependentChatJob, context),
            )
            .execution_options(populate_existing=True)
        )
        if job is None:
            return
        parent = job.parent_conversation_id
        receipt = await deliver_result(db, job, context)
        await db.commit()
    if receipt is not None and receipt.placement == "next_run":
        from app.services.conversation_run_queue_worker import dispatch_next_for_conversation

        await dispatch_next_for_conversation(parent)


async def deliver_after_run(run_id: uuid.UUID, context: OrgContext) -> None:
    """Best effort right after a child run's terminal commit; recovery covers the rest."""
    if not settings.inbox_agent_sources_enabled:
        return
    try:
        async with tenant_session(context, maker=async_session) as db:
            job_id = await db.scalar(
                select(IndependentChatJob.id)
                .join(
                    ConversationRun,
                    ConversationRun.conversation_id == IndependentChatJob.child_conversation_id,
                )
                .where(
                    ConversationRun.id == run_id,
                    IndependentChatJob.result_owed,
                    private_scope_predicate(IndependentChatJob, context),
                )
            )
        if job_id is not None:
            await deliver_job_result(job_id, context)
    except Exception:  # noqa: BLE001 - the queue recovery delivers what is still owed
        logger.warning("task result delivery deferred run_id=%s", run_id, exc_info=True)


async def _stop_overdue(db: AsyncSession, job: IndependentChatJob, context: OrgContext) -> None:
    budget = timedelta(minutes=await effective_limit(db, ASYNC_MAX_MINUTES, context))
    run = await current_job_run(db, job, context)
    if run is None or not run.is_active or run.status not in ("queued", "running"):
        return
    # ConversationRun timestamps are UTC without timezone; job creation uses timestamptz.
    now = datetime.now(UTC).replace(tzinfo=None)
    elapsed = now - (run.started_at or run.created_at)
    if elapsed < budget:
        if now - job.created_at.replace(tzinfo=None) < budget:
            return
        # A resume or follow-up must not reset the task's budget. Count execution in its
        # earlier runs, excluding idle gaps between them (including approval waits).
        from app.services.independent_job_runs import job_run_lineage

        chain = job_run_lineage(context, [job.id])
        intervals = await db.execute(
            select(ConversationRun.started_at, ConversationRun.completed_at)
            .join(chain, chain.c.run_id == ConversationRun.id)
            .where(
                ConversationRun.id != run.id,
                ConversationRun.started_at.is_not(None),
                ConversationRun.completed_at.is_not(None),
            )
        )
        for begin, end in intervals:
            if begin is not None and end is not None:
                elapsed += max(end - begin, timedelta())
        if elapsed < budget:
            return
    locked = await lock_query(
        db,
        LockClass.RUN,
        select(ConversationRun)
        .where(ConversationRun.id == run.id)
        .with_for_update()
        .execution_options(populate_existing=True),
    )
    if locked is None or not locked.is_active or locked.status not in ("queued", "running"):
        return
    job.timed_out_at = datetime.now(UTC)
    await drop_follow_ups(db, job)
    await request_cancel_run(db, locked, reason="stop")


_scan_after: uuid.UUID | None = None


async def recover_task_results() -> None:
    """Deliver what is still owed and stop tasks that ran longer than allowed."""
    global _scan_after  # noqa: PLW0603 - where this process's scan of open tasks resumes
    if not settings.inbox_agent_sources_enabled:
        return
    query = (
        select(
            IndependentChatJob.id,
            IndependentChatJob.org_id,
            IndependentChatJob.tenant_id,
            IndependentChatJob.user_id,
        )
        .where(IndependentChatJob.result_owed)
        .order_by(IndependentChatJob.id)
        .limit(_SCAN)
    )
    if _scan_after is not None:
        query = query.where(IndependentChatJob.id > _scan_after)
    async with platform_session("scheduler.async_task_results", maker=async_session) as platform:
        owed = (await platform.execute(query)).all()
    # Tasks that stay open (an approval nobody decides) never keep later ones from a turn.
    _scan_after = owed[-1][0] if len(owed) == _SCAN else None
    for job_id, org_id, tenant_id, user_id in owed:
        context = OrgContext(org_id=org_id, tenant_id=tenant_id, user_id=user_id)
        try:
            async with tenant_session(context, maker=async_session) as db:
                job = await db.scalar(
                    select(IndependentChatJob)
                    .where(IndependentChatJob.id == job_id)
                    .with_for_update(skip_locked=True)
                    .execution_options(populate_existing=True)
                )
                if job is not None and job.timed_out_at is None:
                    await _stop_overdue(db, job, context)
                    await db.commit()
            await deliver_job_result(job_id, context)
        except Exception:  # noqa: BLE001 - one task must not stop the others
            logger.exception("task result recovery failed job_id=%s", job_id)
