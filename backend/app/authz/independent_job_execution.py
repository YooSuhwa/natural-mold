"""Bind each independent worker invocation to its durable child and approval chain."""

from __future__ import annotations

from uuid import UUID

from sqlalchemy import Select, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.authz.independent_job_authority import require_job_authority
from app.authz.org_context import OrgContext
from app.authz.scoping import private_scope_predicate
from app.exceptions import AppError
from app.models.conversation import INDEPENDENT_JOB_SOURCE, Conversation
from app.models.conversation_run import ConversationRun
from app.models.independent_chat_job import IndependentChatJob
from app.services.independent_job_runs import job_run_lineage
from app.tenancy.limit_balance import balance_of
from app.tenancy.limit_usage import Subject, limit_states
from app.tenancy.limits import quota_error


def independent_job_unavailable() -> AppError:
    return AppError("independent_job_unavailable", "독립 작업을 실행할 수 없습니다", status=409)


async def _is_job_attempt(
    db: AsyncSession,
    job: IndependentChatJob,
    run_id: UUID,
    context: OrgContext,
    *,
    interrupted: bool = False,
) -> bool:
    chain = job_run_lineage(context, [job.id])
    eligible = (
        select(ConversationRun.id)
        .join(chain, chain.c.run_id == ConversationRun.id)
        .where(
            ConversationRun.id == run_id,
            ConversationRun.is_active.is_(not interrupted),
            ConversationRun.status.in_(("interrupted",) if interrupted else ("queued", "running")),
            ConversationRun.cancel_requested_at.is_(None),
        )
    )
    return await db.scalar(eligible) is not None


def _child_job(conversation_id: UUID, context: OrgContext) -> Select[tuple[IndependentChatJob]]:
    return (
        select(IndependentChatJob)
        .where(
            IndependentChatJob.child_conversation_id == conversation_id,
            private_scope_predicate(IndependentChatJob, context),
        )
        .execution_options(populate_existing=True)
    )


async def require_independent_resume_ready(
    db: AsyncSession, conversation_id: UUID, interrupted_run_id: UUID, context: OrgContext
) -> None:
    """Serialize resume against cancellation and recording the child approval."""
    query = _child_job(conversation_id, context)
    job = await db.scalar(query.with_for_update(skip_locked=True))
    if job is None:
        if await db.scalar(query.with_only_columns(IndependentChatJob.id)) is None:
            raise independent_job_unavailable()
    elif job.cancel_requested_at is not None or not await _is_job_attempt(
        db, job, interrupted_run_id, context, interrupted=True
    ):
        raise independent_job_unavailable()
    elif job.pending_approval_run_id is None:
        return
    raise AppError(
        "independent_job_approval_sync_pending",
        "승인 요청을 저장하고 있습니다",
        status=409,
        details={"retryable": True},
    )


async def authorize_independent_job_execution(
    db: AsyncSession,
    *,
    run_id: UUID,
    conversation_id: UUID,
    context: OrgContext,
) -> bool:
    """Refresh the delegation before preparing the child or admitting a new leaf.

    The caller owns the transaction. A marked child whose parent or job was
    deleted must keep failing closed even when its conversation survives.
    """
    source = await db.scalar(
        select(Conversation.source).where(
            Conversation.id == conversation_id, private_scope_predicate(Conversation, context)
        )
    )
    if source is None:
        raise independent_job_unavailable()
    if source != INDEPENDENT_JOB_SOURCE:
        return False
    job = await db.scalar(_child_job(conversation_id, context))
    if job is None or job.cancel_requested_at is not None:
        raise independent_job_unavailable()
    # Acquire all linked private conversations in canonical order before locking
    # the parent/child pair. A later model boundary cannot extend that proof.
    from app.team.context import authorize_conversations, context_teams

    await authorize_conversations(db, context, await context_teams(db, context, conversation_id))
    await require_job_authority(db, job, context)
    if not await _is_job_attempt(db, job, run_id, context):
        raise independent_job_unavailable()
    subject = Subject(job.tenant_id, job.org_id, job.user_id, job.child_agent_id)
    budget = balance_of(await limit_states(db, subject))
    if budget.blocked:
        raise quota_error(budget, amounts=False)
    return True
