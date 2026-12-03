"""Bind background approval metadata and reminders to their still-owned delegation."""

from __future__ import annotations

from collections.abc import Collection
from typing import TYPE_CHECKING
from uuid import UUID

from sqlalchemy import and_, or_, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.sql.elements import ColumnElement

from app.agent_runtime.memory_paths import unsupported_run_source
from app.authz.conversation_agent_checks import current_authz
from app.authz.independent_job_history import job_history_candidates, readable_job_conversations
from app.authz.org_context import OrgContext
from app.authz.scoping import private_scope_predicate
from app.exceptions import AppError
from app.models.approval_request import ApprovalRequest
from app.models.conversation import (
    DEDICATED_CHAT_SOURCES,
    INDEPENDENT_JOB_SOURCE,
    PRIVATE_CHAT_SOURCES,
    ROOM_SOURCE,
    Conversation,
)
from app.models.conversation_run import ConversationRun
from app.models.independent_chat_job import IndependentChatJob
from app.services.independent_job_runs import job_run_lineage

if TYPE_CHECKING:
    from app.authz.room_execution_context import RoomExecutionContext


async def chat_approval_source(
    db: AsyncSession, run: ConversationRun, *, room_context: RoomExecutionContext | None = None
) -> str:
    """Derive the approval label for a CHAT run, including a bound independent child."""
    if run.org_id is None or run.tenant_id is None:
        raise unsupported_run_source()
    context = OrgContext(user_id=run.user_id, org_id=run.org_id, tenant_id=run.tenant_id)
    binding = (
        await db.execute(
            select(Conversation.source, IndependentChatJob.id)
            .select_from(Conversation)
            .outerjoin(
                IndependentChatJob, IndependentChatJob.child_conversation_id == Conversation.id
            )
            .where(
                Conversation.id == run.conversation_id,
                private_scope_predicate(Conversation, context),
            )
        )
    ).one_or_none()
    if binding is None:
        raise unsupported_run_source()
    if room_context is not None:
        from app.approvals.room_recording import matches_room_run
        from app.authz.room_execution_scope import room_execution_preflight_current

        if (
            binding.source == ROOM_SOURCE
            and binding.id is None
            and room_context.access == "execute"
            and room_execution_preflight_current(db, room_context)
            and matches_room_run(run, room_context)
        ):
            return "room"
        raise unsupported_run_source()
    if binding.id is None and binding.source in PRIVATE_CHAT_SOURCES | {"ui", "draft", "side_chat"}:
        return "chat"
    if binding.source != INDEPENDENT_JOB_SOURCE or binding.id is None:
        raise unsupported_run_source()

    # The caller already holds RUN. Read the accepted parent delegation and the
    # exact child's start/follow-up/resume lineage without acquiring a job lock.
    candidates = (
        job_history_candidates(context, current_authz())
        .where(
            IndependentChatJob.id == binding.id, IndependentChatJob.cancel_requested_at.is_(None)
        )
        .subquery()
    )
    lineage = job_run_lineage(context, [binding.id])
    verified = await db.scalar(
        select(lineage.c.run_id)
        .join(candidates, candidates.c.job_id == lineage.c.job_id)
        .where(lineage.c.run_id == run.id)
    )
    if verified is None:
        raise unsupported_run_source()
    return "subagent"


def _has_visible_job(context: OrgContext) -> ColumnElement[bool]:
    chain = job_run_lineage(context)
    jobs = job_history_candidates(context, current_authz()).subquery()
    return (
        select(chain.c.run_id)
        .join(jobs, jobs.c.job_id == chain.c.job_id)
        .join(IndependentChatJob, IndependentChatJob.id == chain.c.job_id)
        .where(
            IndependentChatJob.cancel_requested_at.is_(None),
            chain.c.run_id == ApprovalRequest.run_id,
            chain.c.conversation_id == ApprovalRequest.conversation_id,
            ApprovalRequest.org_id == context.org_id,
            ApprovalRequest.tenant_id == context.tenant_id,
            ApprovalRequest.subject_user_id == context.user_id,
            ApprovalRequest.decider_user_id == context.user_id,
        )
        .correlate(ApprovalRequest)
        .exists()
    )


async def readable_approval(db: AsyncSession, context: OrgContext) -> ColumnElement[bool]:
    source = (
        select(Conversation.id)
        .where(Conversation.id == ApprovalRequest.conversation_id)
        .correlate(ApprovalRequest)
    )
    independent = source.where(Conversation.source == INDEPENDENT_JOB_SOURCE).exists()
    # Personal approval rules cannot authorize an unbound room assignment.
    personal = and_(
        ApprovalRequest.room_assignment_id.is_(None),
        ApprovalRequest.source != ROOM_SOURCE,
        ~source.where(Conversation.source.in_(DEDICATED_CHAT_SOURCES | {ROOM_SOURCE})).exists(),
    )
    if current_authz().enforces("agent"):
        try:
            confirmed = await authorized_independent_approval_ids(db, context, None)
        except AppError as exc:
            if exc.status < 500:
                raise
            return and_(personal, ~independent)
        return and_(personal, or_(~independent, ApprovalRequest.id.in_(confirmed)))
    return and_(personal, or_(~independent, _has_visible_job(context)))


async def authorized_independent_approval_ids(
    db: AsyncSession,
    context: OrgContext,
    request_ids: Collection[UUID] | None,
) -> set[UUID]:
    if request_ids is not None and not request_ids:
        return set()
    query = (
        select(
            ApprovalRequest.id,
            IndependentChatJob.id.label("job_id"),
        )
        .join(
            IndependentChatJob,
            IndependentChatJob.child_conversation_id == ApprovalRequest.conversation_id,
        )
        .where(_has_visible_job(context))
    )
    if request_ids is not None:
        query = query.where(ApprovalRequest.id.in_(request_ids))
    rows = (await db.execute(query)).all()
    authz = current_authz()
    if not rows or not authz.enforces("agent"):
        return {row.id for row in rows}
    visible = await readable_job_conversations(
        db,
        context,
        job_ids={r.job_id for r in rows},
        authz=authz,
        propagate_outage=True,
    )
    return {row.id for row in rows if row.job_id in visible}


async def independent_job_approval_is_current(
    db: AsyncSession,
    row: ApprovalRequest,
    context: OrgContext,
) -> bool:
    """Ordinary rows keep their own policy; an independent child must still be waiting."""
    if row.room_assignment_id is not None or row.source == ROOM_SOURCE:
        from app.approvals.room_visibility import room_approval_is_current

        return await room_approval_is_current(db, row, context)
    if row.conversation_id is None:
        return row.kind != "tool"
    source = await db.scalar(
        select(Conversation.source).where(Conversation.id == row.conversation_id)
    )
    if source == ROOM_SOURCE or source in DEDICATED_CHAT_SOURCES:
        return False
    if source != INDEPENDENT_JOB_SOURCE:
        return source is not None
    if row.id not in await authorized_independent_approval_ids(db, context, [row.id]):
        return False
    if row.status != "pending":
        return True
    from app.services.independent_job_runs import current_job_run

    job = await db.scalar(
        select(IndependentChatJob).where(
            IndependentChatJob.child_conversation_id == row.conversation_id,
            private_scope_predicate(IndependentChatJob, context),
        )
    )
    if job is None:
        return False
    run = await current_job_run(db, job, context)
    return run is not None and run.id == row.run_id and run.status == "interrupted"
