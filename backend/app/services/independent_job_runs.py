"""The initial independent run, the runs its parent's follow-ups started, and their
approval resumes form the job's result."""

from __future__ import annotations

from collections.abc import Collection, Sequence
from dataclasses import dataclass
from datetime import datetime
from uuid import UUID

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.sql.elements import ColumnElement
from sqlalchemy.sql.selectable import CTE, Subquery

from app.authz.conversation_input_scope import owned_input_predicate
from app.authz.independent_job_history import job_follow_up_input_scope, readable_job_conversations
from app.authz.moldy_tasks import shares_task_limit, uses_task_slot
from app.authz.org_context import OrgContext
from app.authz.organization_execution_locks import lock_run_capacity
from app.authz.scoping import private_scope_predicate
from app.database import is_postgres
from app.feature_settings import ASYNC_MAX_OPEN, effective_limit
from app.models.agent import Agent
from app.models.conversation import INDEPENDENT_JOB_SOURCE, Conversation
from app.models.conversation_run import ConversationRun
from app.models.conversation_run_input import ConversationRunInput
from app.models.independent_chat_job import IndependentChatJob
from app.models.model import Model
from app.schemas.independent_chat_job import IndependentJobOut, JobStatus


def job_run_lineage(context: OrgContext, job_ids: Sequence[UUID] | None = None) -> CTE:
    """Reach only the initial child and its legitimate resumes in the exact private scope."""
    scope = (
        private_scope_predicate(ConversationRun, context),
        ConversationRun.run_source == "CHAT",
    )
    found = (
        select(
            IndependentChatJob.id.label("job_id"),
            ConversationRun.id.label("run_id"),
            ConversationRun.conversation_id,
            ConversationRun.agent_id,
            ConversationRun.parent_run_id,
            ConversationRun.status,
        )
        .join(ConversationRun, ConversationRun.id == IndependentChatJob.child_run_id)
        .join(Conversation, Conversation.id == IndependentChatJob.child_conversation_id)
        .where(
            private_scope_predicate(IndependentChatJob, context),
            private_scope_predicate(Conversation, context),
            Conversation.source == INDEPENDENT_JOB_SOURCE,
            ConversationRun.conversation_id == Conversation.id,
            ConversationRun.agent_id == IndependentChatJob.child_agent_id,
            ConversationRun.source == "start",
            ConversationRun.parent_run_id.is_(None),
            *scope,
        )
    )
    if job_ids is not None:
        found = found.where(IndependentChatJob.id.in_(job_ids))
    follow_up = (
        select(
            IndependentChatJob.id.label("job_id"),
            ConversationRun.id.label("run_id"),
            ConversationRun.conversation_id,
            ConversationRun.agent_id,
            ConversationRun.parent_run_id,
            ConversationRun.status,
        )
        .join(ConversationRunInput, ConversationRunInput.sender_task_id == IndependentChatJob.id)
        .join(ConversationRun, ConversationRun.id == ConversationRunInput.run_id)
        .join(Conversation, Conversation.id == IndependentChatJob.child_conversation_id)
        .where(
            private_scope_predicate(IndependentChatJob, context),
            private_scope_predicate(Conversation, context),
            Conversation.source == INDEPENDENT_JOB_SOURCE,
            job_follow_up_input_scope(),
            ConversationRun.conversation_id == Conversation.id,
            ConversationRun.agent_id == IndependentChatJob.child_agent_id,
            ConversationRun.source == "chat",
            ConversationRun.parent_run_id.is_(None),
            *scope,
        )
    )
    if job_ids is not None:
        follow_up = follow_up.where(IndependentChatJob.id.in_(job_ids))
    seeds = found.union(follow_up).subquery("job_run_seeds")
    chain = select(
        seeds.c.job_id,
        seeds.c.run_id,
        seeds.c.conversation_id,
        seeds.c.agent_id,
        seeds.c.parent_run_id,
        seeds.c.status,
    ).cte(recursive=True)
    return chain.union(
        select(
            chain.c.job_id,
            ConversationRun.id,
            ConversationRun.conversation_id,
            ConversationRun.agent_id,
            ConversationRun.parent_run_id,
            ConversationRun.status,
        ).where(
            *scope,
            ConversationRun.parent_run_id == chain.c.run_id,
            chain.c.status == "interrupted",
            ConversationRun.source == "resume",
            ConversationRun.conversation_id == chain.c.conversation_id,
            ConversationRun.agent_id == chain.c.agent_id,
        )
    )


def _is_latest_resume(chain: CTE) -> ColumnElement[bool]:
    successor = chain.alias("successor")
    return (
        ~select(successor.c.run_id)
        .where(successor.c.job_id == chain.c.job_id, successor.c.parent_run_id == chain.c.run_id)
        .exists()
    )


async def current_job_run(
    db: AsyncSession, job: IndependentChatJob, context: OrgContext, *, lock: bool = False
) -> ConversationRun | None:
    chain = job_run_lineage(context, [job.id])
    query = (
        select(ConversationRun)
        .join(chain, chain.c.run_id == ConversationRun.id)
        .where(_is_latest_resume(chain))
        .order_by(ConversationRun.created_at.desc(), ConversationRun.id.desc())
        .limit(1)
    )
    if lock:
        query = query.with_for_update(of=ConversationRun)
    return await db.scalar(query.execution_options(populate_existing=True))


def _ranked_job_runs(context: OrgContext, job_ids: Sequence[UUID]) -> Subquery:
    chain = job_run_lineage(context, job_ids)
    return (
        select(
            chain.c.job_id,
            chain.c.run_id,
            chain.c.conversation_id,
            chain.c.status,
            func.row_number()
            .over(
                partition_by=chain.c.job_id,
                order_by=(ConversationRun.created_at.desc(), ConversationRun.id.desc()),
            )
            .label("rank"),
        )
        .join(ConversationRun, ConversationRun.id == chain.c.run_id)
        .where(_is_latest_resume(chain))
        .subquery()
    )


@dataclass(frozen=True, slots=True)
class TaskRun:
    """The run an agent-started task stands on now."""

    job_id: UUID
    run_id: UUID
    status: str
    source: str
    created_at: datetime
    stopped: bool

    @property
    def open(self) -> bool:
        """Still to be worked on: accepted, working, or waiting for the user's approval."""
        if self.status in ("queued", "running", "canceling"):
            return True
        return self.status == "interrupted" and not self.stopped


async def agent_task_runs(
    db: AsyncSession, conversation_id: UUID, context: OrgContext
) -> list[TaskRun]:
    """The latest run of every task this conversation's agent started."""
    job_ids = (
        await db.scalars(
            select(IndependentChatJob.id).where(
                private_scope_predicate(IndependentChatJob, context),
                shares_task_limit(
                    context, conversation_id, IndependentChatJob.parent_conversation_id
                ),
                uses_task_slot(),
            )
        )
    ).all()
    if not job_ids:
        return []
    ranked = _ranked_job_runs(context, job_ids)
    rows = await db.execute(
        select(
            ranked.c.job_id,
            ranked.c.run_id,
            ranked.c.status,
            ConversationRun.source,
            ConversationRun.created_at,
            IndependentChatJob.cancel_requested_at.is_not(None)
            | IndependentChatJob.timed_out_at.is_not(None)
            | ConversationRun.error_code.is_not_distinct_from("team_reply_closed"),
        )
        .join(IndependentChatJob, IndependentChatJob.id == ranked.c.job_id)
        .join(ConversationRun, ConversationRun.id == ranked.c.run_id)
        .where(ranked.c.rank == 1)
        .execution_options(autoflush=False)
    )
    return [TaskRun(*row) for row in rows]


async def reached_open_task_limit(
    db: AsyncSession, parent_id: UUID, context: OrgContext
) -> int | None:
    """Whether the parent already has as many unfinished tasks as it may keep.

    Tasks that work, wait for a turn to work and wait for the user's approval all count.
    How many of them work at once is a separate limit (``app.async_tasks.slots``).
    """
    if is_postgres(db):
        await lock_run_capacity(db, context.tenant_id)
    opened = await open_agent_task_count(db, parent_id, context)
    limit = await effective_limit(db, ASYNC_MAX_OPEN, context)
    return opened if opened >= limit else None


async def open_agent_task_count(
    db: AsyncSession, conversation_id: UUID, context: OrgContext
) -> int:
    runs = await agent_task_runs(db, conversation_id, context)
    opened = sum(run.open for run in runs) + await split_count(
        db, conversation_id, context, working=False
    )
    ended = [run.job_id for run in runs if not run.open and not run.stopped]
    if not ended:
        return opened
    reopened = await db.scalar(
        select(func.count(func.distinct(ConversationRunInput.sender_task_id))).where(
            ConversationRunInput.sender_task_id.in_(ended),
            ConversationRunInput.source == "parent_instruction",
            ConversationRunInput.status == "pending",
            owned_input_predicate(context),
        )
    )
    return opened + int(reopened or 0)


async def describe_jobs(
    db: AsyncSession,
    jobs: Sequence[IndependentChatJob],
    context: OrgContext,
    *,
    screen: bool = False,
    locked: bool = False,
) -> list[IndependentJobOut]:
    """``screen``: without the title that an answer gave which the screen of the chat does not
    show (``returned_turns.shown_turns``). ``locked``: the caller holds locks, so that cannot be
    checked, and no title that an answer gave is told of a chat with a team."""
    from app.services.returned_turns import may_hide, shown_turns

    if not jobs:
        return []
    ranked = _ranked_job_runs(context, [job.id for job in jobs])
    rows = await db.execute(
        select(
            ranked.c.job_id,
            ConversationRun,
            Conversation.agent_name_snapshot,
            Conversation.title,
            may_hide(IndependentChatJob.parent_conversation_id),
        )
        .join(IndependentChatJob, IndependentChatJob.id == ranked.c.job_id)
        .join(ConversationRun, ConversationRun.id == ranked.c.run_id)
        .join(Conversation, Conversation.id == ConversationRun.conversation_id)
        .where(ranked.c.rank == 1)
        .execution_options(populate_existing=True, autoflush=False)
    )
    by_job, teams = {}, set()
    for ident, run, name, title, in_team in rows:
        by_job[ident] = (run, name, title)
        if in_team:
            teams.add(ident)
    denied: set[UUID] = set()
    for chat in {job.parent_conversation_id for job in jobs if screen and job.id in teams}:
        denied |= (await shown_turns(db, context, chat)).denied
    from app.conversation_gate.metadata import VisibleTitles

    titles = await VisibleTitles.for_list(db, context)
    readable = await readable_job_conversations(db, context, job_ids=list(by_job))
    named = await db.execute(
        select(Agent.id, Model.display_name)
        .join(Model, Model.id == Agent.model_id)
        .where(Agent.id.in_({job.child_agent_id for job in jobs}))
    )
    models: dict[UUID, str] = dict(named.tuples().all())
    views = []
    for job in jobs:
        if job.id not in by_job:
            continue
        run, name, title = by_job[job.id]
        view = _job_view(job, run, name)
        view.model_name = models.get(job.child_agent_id)
        told = job.parent_run_id not in denied and not (
            locked and job.id in teams and job.origin == "agent"
        )
        if told and readable.get(job.id) == job.child_conversation_id:
            view.task_title = await titles.title(title)
        views.append(view)
    await titles.confirm(db, context)
    return views


async def describe_readable_jobs(
    db: AsyncSession,
    jobs: Sequence[IndependentChatJob],
    context: OrgContext,
    *,
    screen: bool = False,
) -> list[IndependentJobOut]:
    visible = await readable_job_conversations(db, context, job_ids=[job.id for job in jobs])
    return await describe_jobs(
        db, [job for job in jobs if job.id in visible], context, screen=screen
    )


async def describe_job(
    db: AsyncSession, job: IndependentChatJob, context: OrgContext, *, locked: bool = False
) -> IndependentJobOut | None:
    result = await describe_jobs(db, [job], context, screen=not locked, locked=locked)
    return result[0] if result else None


def _job_view(job: IndependentChatJob, run: ConversationRun, child_name: str) -> IndependentJobOut:
    status: JobStatus
    match run.status:
        case "completed" | "failed" | "stale" if (
            job.cancel_requested_at is not None
            and run.completed_at is not None
            and run.completed_at <= job.cancel_requested_at.replace(tzinfo=None)
        ):
            status = "canceled"
        case "interrupted" if run.error_code == "team_reply_closed" and not job.cancel_requested_at:
            status = "failed"
        case "interrupted" if (
            not job.cancel_requested_at
            and (run.metadata_json or {}).get("team_reply_wait")
            and (run.metadata_json or {}).get("team_user_decision")
        ):
            status = "waiting_for_decision"
        case "interrupted":
            status = (
                "canceled"
                if job.cancel_requested_at
                else (
                    "waiting_for_reply"
                    if (run.metadata_json or {}).get("team_reply_wait")
                    else "waiting_for_approval"
                )
            )
        case "failed" if run.error_code == "prepared_run_lease_missing":
            status = "needs_review"
        case "stale":
            status = "needs_review"
        case "queued" | "running" | "canceling" | "completed" | "canceled" as ordinary:
            status = ordinary
        case _:
            status = "failed"
    return IndependentJobOut(
        id=job.id,
        parent_agent_id=job.parent_agent_id,
        parent_conversation_id=job.parent_conversation_id,
        parent_run_id=job.parent_run_id,
        child_agent_id=job.child_agent_id,
        child_agent_name=child_name,
        child_conversation_id=job.child_conversation_id,
        child_run_id=run.id,
        created_at=job.created_at,
        ended_at=run.completed_at
        if status in {"failed", "canceled", "completed", "needs_review"}
        else None,
        status=status,
        reason_code={
            "independent_job_unsupported": "independent_runtime_unavailable",
            "quota_exceeded": "quota_exceeded",
            "CONVERSATION_NOT_FOUND": "unavailable",
            "authority_revoked": "unavailable",
        }.get(run.error_code or ""),
        origin="agent" if job.origin == "agent" else "user",
    )


async def readable_independent_child_run_ids(
    db: AsyncSession,
    *,
    conversation_id: UUID,
    run_ids: Collection[UUID] | None = None,
    context: OrgContext,
) -> set[UUID]:
    """Read only the original run and its resumes, optionally intersect a candidate page."""
    if run_ids is not None and not run_ids:
        return set()
    pairs = await readable_job_conversations(db, context, conversation_ids=[conversation_id])
    if not pairs:
        return set()
    chain = job_run_lineage(context, list(pairs))
    query = select(chain.c.run_id)
    if run_ids is not None:
        query = query.where(chain.c.run_id.in_(run_ids))
    return set(await db.scalars(query.execution_options(autoflush=False)))


async def can_read_independent_child_run(
    db: AsyncSession,
    *,
    conversation_id: UUID,
    run_id: UUID,
    context: OrgContext,
) -> bool:
    return run_id in await readable_independent_child_run_ids(
        db,
        conversation_id=conversation_id,
        run_ids=[run_id],
        context=context,
    )


async def readable_independent_child_conversation_ids(
    db: AsyncSession,
    *,
    conversation_ids: Collection[UUID],
    context: OrgContext,
) -> set[UUID]:
    pairs = await readable_job_conversations(db, context, conversation_ids=conversation_ids)
    if not pairs:
        return set()
    initial = job_run_lineage(context, list(pairs))
    query = select(initial.c.conversation_id).where(initial.c.parent_run_id.is_(None))
    return set(await db.scalars(query.execution_options(autoflush=False)))


async def can_read_independent_child_conversation(
    db: AsyncSession,
    *,
    conversation_id: UUID,
    context: OrgContext,
) -> bool:
    return conversation_id in await readable_independent_child_conversation_ids(
        db,
        conversation_ids=[conversation_id],
        context=context,
    )


async def notification_jobs_visible(
    db: AsyncSession,
    refs: dict[UUID, tuple[UUID, UUID]],
    context: OrgContext,
    *,
    propagate_outage: bool = False,
) -> set[UUID]:
    visible = await readable_job_conversations(
        db, context, job_ids=refs.keys(), propagate_outage=propagate_outage
    )
    if not visible:
        return set()
    ranked = _ranked_job_runs(context, list(visible))
    rows = await db.execute(
        select(ranked.c.job_id, ranked.c.conversation_id, ranked.c.run_id)
        .where(ranked.c.rank == 1, ranked.c.status == "completed")
        .execution_options(autoflush=False)
    )
    return {
        job_id
        for job_id, conversation_id, run_id in rows
        if refs[job_id] == (conversation_id, run_id)
    }


async def notification_job_is_visible(
    db: AsyncSession, *, job_id: UUID, conversation_id: UUID, run_id: UUID, context: OrgContext
) -> bool:
    return job_id in await notification_jobs_visible(
        db, {job_id: (conversation_id, run_id)}, context
    )


async def split_count(
    db: AsyncSession, conversation_id: UUID, context: OrgContext, *, working: bool
) -> int:
    from app.models.team import Split, Team

    states = ("running",) if working else ("queued", "running", "waiting")
    count = await db.scalar(
        select(func.count(Split.id))
        .join(Team, Team.id == Split.team_id)
        .where(
            shares_task_limit(context, conversation_id, Team.conversation_id),
            Team.closed.is_(False),
            Split.state.in_(states),
            private_scope_predicate(Split, context),
            private_scope_predicate(Team, context),
        )
    )
    return int(count or 0)
