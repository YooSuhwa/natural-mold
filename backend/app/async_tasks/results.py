"""Give a finished task's result to the conversation that started it, once.

An agent-started task stays open until every finished run in its lineage is settled
and it has no waiting follow-up. Each transaction advances the task's delivery cursor
together with its parent's inbox entry, unless the subagent leaves only a notice.
The inbox accepts one delivery per task, run and outcome.

Two callers: the worker that ends the child run (right after its terminal commit), and the
API's queue recovery, which finds what a stopped worker left and what ended on another
path (a stale run, a cancellation settled without a worker).
"""

from __future__ import annotations

import logging
import uuid
from collections import defaultdict
from datetime import UTC, datetime, timedelta
from typing import Final

from fastapi import HTTPException
from sqlalchemy import func, or_, select, tuple_
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import aliased

from app.authz.execution_lock_cursor import LockClass
from app.authz.moldy_tasks import uses_task_slot
from app.authz.org_context import OrgContext
from app.authz.organization_execution_gateway import lock_query
from app.authz.scoping import private_scope_predicate, same_private_scope
from app.config import settings
from app.conversation_runs.inbox import AgentInput, InboxReceipt, admit_inbox_post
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
from app.services.independent_job_runs import current_job_run, job_run_lineage

logger = logging.getLogger(__name__)
_ENDED: Final = {
    "completed": "success",
    "canceled": "cancelled",
    "failed": "error",
    "stale": "error",
}
_NO_ANSWER: Final = "(The subagent finished without a final answer.)"
_SCAN: Final = 256


async def task_answer(
    db: AsyncSession, job: IndependentChatJob, context: OrgContext, *, run_id: uuid.UUID
) -> str:
    """The subagent's final answer as its parent may read it (projected, masked)."""
    from app.approvals.api_runs import final_answer
    from app.services.chat.secrets import collect_conversation_secret_values

    child = await db.get(Conversation, job.child_conversation_id)
    if child is None:
        return _NO_ANSWER
    secrets = await collect_conversation_secret_values(db, child, context)
    return (await final_answer(db, context, child.id, secrets, run_id=run_id)).strip() or _NO_ANSWER


async def _next_result(
    db: AsyncSession, job: IndependentChatJob, context: OrgContext
) -> tuple[ConversationRun, bool] | None:
    """Find the oldest unsettled terminal run and any later instruction in one snapshot."""
    run = ConversationRun
    chain = job_run_lineage(context, [job.id])
    order = (run.created_at, run.id)
    history = (
        select(run.id, func.lead(run.id).over(order_by=order).label("later"))
        .join(chain, chain.c.run_id == run.id)
        .subquery()
    )
    queued = select(ConversationRunInput.id).where(
        ConversationRunInput.conversation_id == job.child_conversation_id,
        ConversationRunInput.source == PARENT_INSTRUCTION,
        ConversationRunInput.sender_task_id == job.id,
        ConversationRunInput.status == "pending",
    )
    held = select(ConversationRunSteer.id).where(
        ConversationRunSteer.conversation_id == job.child_conversation_id,
        ConversationRunSteer.source == PARENT_INSTRUCTION,
        ConversationRunSteer.sender_task_id == job.id,
        ConversationRunSteer.status.in_(("pending", "held")),
    )
    query = (
        select(run, or_(history.c.later.is_not(None), queued.exists(), held.exists()))
        .join(history, history.c.id == run.id)
        .where(
            run.is_active.is_(False),
            or_(
                run.status.in_(_ENDED),
                (run.status == "interrupted") & (run.error_code == "team_reply_closed"),
            ),
        )
        .order_by(*order)
        .limit(1)
    )
    if cursor := job.result_delivered_run_id:
        checkpoint = select(*order).where(run.id == cursor).correlate(None).scalar_subquery()
        query = query.where(tuple_(*order) > checkpoint)
    row = (await db.execute(query)).first()
    return (row[0], bool(row[1])) if row is not None else None


async def deliver_result(
    db: AsyncSession, job: IndependentChatJob, context: OrgContext
) -> InboxReceipt | None:
    """Record the next finished run in its parent's inbox and advance the task cursor."""
    from app.services.conversation_run_steers import lock_steer_conversation

    if not job.result_owed or not settings.inbox_agent_sources_enabled:
        return None
    stopped = job.cancel_requested_at is not None and job.timed_out_at is None
    if not stopped and await _next_result(db, job, context) is None:
        return None

    can_post = job.notify_parent and not stopped
    destination = job.parent_conversation_id
    if can_post and job.origin == "user":
        from app.authz.moldy_tasks import continued_execution

        destination = (
            await continued_execution(db, context, job.parent_conversation_id) or destination
        )
    if can_post:
        try:
            await lock_steer_conversation(db, destination, context)
        except (AppError, HTTPException) as refused:
            code = refused.status if isinstance(refused, AppError) else refused.status_code
            if code >= 500:
                raise
            logger.info("task result not deliverable job_id=%s status=%s", job.id, code)
            can_post = False
    locked = await db.scalar(
        select(IndependentChatJob)
        .where(
            IndependentChatJob.id == job.id, private_scope_predicate(IndependentChatJob, context)
        )
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    if locked is None or not locked.result_owed:
        return None
    job = locked
    if job.cancel_requested_at is not None and job.timed_out_at is None:
        job.result_owed = False
        await db.flush()
        return None

    if job.origin == "user" and job.notify_parent:
        from app.authz.moldy_tasks import continued_execution

        current = await continued_execution(db, context, job.parent_conversation_id)
        if (current or job.parent_conversation_id) != destination:
            return None
    ready = await _next_result(db, job, context)
    if ready is None:
        return None
    run, follow_up = ready
    receipt: InboxReceipt | None = None
    managed = None
    if can_post and job.origin == "user":
        from app.services.moldy_results import eligible

        managed = await eligible(db, context, job, destination=destination)
        can_post = managed is not None and not follow_up and run.status == "completed"
    if can_post:
        timed_out = job.timed_out_at is not None and run.status == "canceled" and not follow_up
        status = (
            "error"
            if run.error_code == "team_reply_closed"
            else "timeout"
            if timed_out
            else _ENDED[run.status]
        )
        if managed:
            from app.conversation_gate.ingress import RESULT_NOTICE

            text = RESULT_NOTICE
        elif status == "success":
            text = await task_answer(db, job, context, run_id=run.id)
        elif run.error_code == "team_reply_closed":
            text = "필수 질문에 대한 답변을 반영하지 못해 작업을 종료했습니다."
        elif status == "timeout":
            text = "The task ran longer than allowed and was stopped."
        elif status == "cancelled":
            text = "The task's run was cancelled before it finished."
        else:
            text = f"The subagent's run failed ({run.error_code or 'error'})."
        name = (
            None
            if managed
            else await db.scalar(
                select(Conversation.agent_name_snapshot).where(
                    Conversation.id == job.child_conversation_id
                )
            )
        )
        details = {"task-id": str(job.id), "agent-name": name or "subagent", "status": status}
        if follow_up:
            details["superseded"] = "yes"
        try:
            receipt = await admit_inbox_post(
                db,
                AgentInput(
                    conversation_id=destination,
                    context=context,
                    source="subagent_result",
                    text=text,
                    delivery_key=f"{job.id}:{run.id}:{status}",
                    separate_turn=managed is not None,
                    sender=InputSender(job.child_conversation_id, run.id, job.id),
                    details=details,
                ),
            )
        except (AppError, HTTPException) as refused:
            code = refused.status if isinstance(refused, AppError) else refused.status_code
            if code >= 500:
                raise
            logger.info("task result not deliverable job_id=%s status=%s", job.id, code)
    if managed and receipt and receipt.input and receipt.created:
        from app.services.moldy_results import record

        await record(db, context, managed[0], run.id, receipt.input)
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
        receipt = await deliver_result(db, job, context)
        parent = (
            receipt.input.conversation_id
            if receipt and receipt.input
            else job.parent_conversation_id
        )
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
    except Exception:
        logger.warning("task result delivery deferred run_id=%s", run_id, exc_info=True)


async def _stop_overdue(db: AsyncSession, job: IndependentChatJob, context: OrgContext) -> None:
    budget = timedelta(minutes=await effective_limit(db, ASYNC_MAX_MINUTES, context))
    run = await current_job_run(db, job, context)
    if run is None or not run.is_active or run.status not in ("queued", "running"):
        return
    now = datetime.now(UTC).replace(tzinfo=None)
    begun = run.started_at
    if begun is None:
        from app.async_tasks.slots import turn_taken_at

        turn = await turn_taken_at(db, context, run.id)
        if turn is None:
            return
        begun = max(run.created_at, turn)
    elapsed = now - begun
    if elapsed < budget:
        if now - job.created_at.replace(tzinfo=None) < budget:
            return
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


async def _running_initial_tasks(context: OrgContext, job_ids: list[uuid.UUID]) -> set[uuid.UUID]:
    """Find first runs with neither a result to deliver nor a budget that can have expired."""
    job, run = IndependentChatJob, ConversationRun
    other_run = aliased(ConversationRun)
    async with tenant_session(context, maker=async_session) as db:
        minutes = await effective_limit(db, ASYNC_MAX_MINUTES, context)
        cutoff = datetime.now(UTC) - timedelta(minutes=minutes)
        ids = await db.scalars(
            select(job.id)
            .join(run, run.id == job.child_run_id)
            .where(
                job.id.in_(job_ids),
                private_scope_predicate(job, context),
                private_scope_predicate(run, context),
                job.cancel_requested_at.is_(None),
                job.timed_out_at.is_(None),
                job.result_delivered_run_id.is_(None),
                job.created_at > cutoff,
                run.conversation_id == job.child_conversation_id,
                run.agent_id == job.child_agent_id,
                run.source == "start",
                run.cancel_requested_at.is_(None),
                run.is_active,
                run.status.in_(("queued", "running")),
                func.coalesce(run.started_at, run.created_at) > cutoff.replace(tzinfo=None),
                ~select(other_run.id)
                .where(other_run.conversation_id == run.conversation_id, other_run.id != run.id)
                .exists(),
            )
        )
        return set(ids)


_scan_after: uuid.UUID | None = None


async def recover_task_results() -> None:
    """Deliver what is still owed and stop tasks that ran longer than allowed."""
    global _scan_after
    job, run = IndependentChatJob, ConversationRun
    managed = (
        (job.origin == "user")
        & job.timed_out_at.is_(None)
        & job.cancel_requested_at.is_(None)
        & uses_task_slot()
        & select(run.id)
        .where(
            same_private_scope(run, job),
            run.conversation_id == job.child_conversation_id,
            run.agent_id == job.child_agent_id,
            run.is_active,
            run.status.in_(("queued", "running")),
        )
        .exists()
    )
    query = (
        select(
            IndependentChatJob.id,
            IndependentChatJob.org_id,
            IndependentChatJob.tenant_id,
            IndependentChatJob.user_id,
        )
        .where(or_(managed, job.result_owed) if settings.inbox_agent_sources_enabled else managed)
        .order_by(IndependentChatJob.id)
        .limit(_SCAN)
    )
    if _scan_after is not None:
        query = query.where(IndependentChatJob.id > _scan_after)
    async with platform_session("scheduler.async_task_results", maker=async_session) as platform:
        owed = (await platform.execute(query)).all()
    _scan_after = owed[-1][0] if len(owed) == _SCAN else None
    by_owner: dict[OrgContext, list[uuid.UUID]] = defaultdict(list)
    for job_id, org_id, tenant_id, user_id in owed:
        by_owner[OrgContext(org_id=org_id, tenant_id=tenant_id, user_id=user_id)].append(job_id)
    for context, job_ids in by_owner.items():
        try:
            deferred = await _running_initial_tasks(context, job_ids)
        except Exception:
            logger.exception("could not preselect running tasks for recovery")
            deferred = set()
        for job_id in job_ids:
            if job_id not in deferred:
                await _recover_job(job_id, context)


async def _recover_job(job_id: uuid.UUID, context: OrgContext) -> None:
    try:
        async with tenant_session(context, maker=async_session) as db:
            job = await db.scalar(
                select(IndependentChatJob)
                .where(
                    private_scope_predicate(IndependentChatJob, context),
                    IndependentChatJob.id == job_id,
                    IndependentChatJob.cancel_requested_at.is_(None),
                    IndependentChatJob.timed_out_at.is_(None),
                    uses_task_slot(),
                )
                .with_for_update(skip_locked=True)
                .execution_options(populate_existing=True)
            )
            if job is not None:
                await _stop_overdue(db, job, context)
                await db.commit()
        if settings.inbox_agent_sources_enabled:
            await deliver_job_result(job_id, context)
    except Exception:
        logger.exception("task result recovery failed job_id=%s", job_id)
