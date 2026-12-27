"""Bind self work to its main chat and to the original independent job."""

from uuid import UUID

from sqlalchemy import ColumnElement, and_, func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import aliased

from app.authz.org_context import OrgContext
from app.authz.scoping import private_scope_predicate, same_private_scope
from app.config import settings
from app.error_codes import conversation_not_found
from app.exceptions import ConflictError
from app.feature_settings import MOLDY_MAIN, effective_setting
from app.models.agent import Agent
from app.models.conversation import Conversation
from app.models.conversation_run import ConversationRun
from app.models.independent_chat_job import IndependentChatJob, consumes_task_slot
from app.models.moldy import MoldyContext, MoldyProfile, MoldyRequest, MoldyStep, MoldyWork


def uses_task_slot() -> ColumnElement[bool]:
    managed = (
        select(MoldyStep.id)
        .where(
            same_private_scope(MoldyStep, IndependentChatJob),
            MoldyStep.independent_job_id == IndependentChatJob.id,
            MoldyStep.original_run_id == IndependentChatJob.parent_run_id,
        )
        .correlate(IndependentChatJob)
        .exists()
    )
    return or_(consumes_task_slot(), managed)


def shares_task_limit(ctx: OrgContext, parent_id: UUID, column) -> ColumnElement[bool]:
    sibling = aliased(MoldyContext)
    executions = (
        select(sibling.execution_conversation_id)
        .select_from(MoldyContext)
        .join(sibling, sibling.profile_id == MoldyContext.profile_id)
        .where(
            private_scope_predicate(MoldyContext, ctx),
            private_scope_predicate(sibling, ctx),
            MoldyContext.execution_conversation_id == parent_id,
            MoldyContext.purpose == "main",
            sibling.purpose == "main",
            sibling.main_conversation_id == MoldyContext.main_conversation_id,
            sibling.main_generation == MoldyContext.main_generation,
        )
    )
    return or_(column == parent_id, column.in_(executions))


async def continued_execution(db: AsyncSession, ctx: OrgContext, parent_id: UUID) -> UUID | None:
    active = aliased(MoldyContext)
    return await db.scalar(
        select(active.execution_conversation_id)
        .select_from(MoldyContext)
        .join(active, active.profile_id == MoldyContext.profile_id)
        .join(Conversation, Conversation.id == MoldyContext.execution_conversation_id)
        .join(MoldyRequest, MoldyRequest.execution_request_id == active.execution_conversation_id)
        .where(
            private_scope_predicate(MoldyContext, ctx),
            private_scope_predicate(active, ctx),
            private_scope_predicate(MoldyRequest, ctx),
            private_scope_predicate(Conversation, ctx),
            MoldyContext.execution_conversation_id == parent_id,
            MoldyContext.checkpoint_id.is_not_distinct_from(
                Conversation.active_branch_checkpoint_id
            ),
            MoldyContext.active.is_(False),
            MoldyContext.purpose == "main",
            active.active.is_(True),
            active.purpose == "main",
            active.main_generation == MoldyContext.main_generation,
            active.main_conversation_id == MoldyContext.main_conversation_id,
            active.context_revision > MoldyContext.context_revision,
            MoldyRequest.operation == "session",
            MoldyRequest.target_id == active.main_conversation_id,
            MoldyRequest.main_generation == active.main_generation,
        )
    )


async def result_successor(
    db: AsyncSession, ctx: OrgContext, previous: MoldyContext, destination: UUID
) -> MoldyContext | None:
    """Each skipped revision must be a session handover, including after a branch round trip."""
    if await continued_execution(db, ctx, previous.execution_conversation_id) != destination:
        return None
    scope = (
        private_scope_predicate(MoldyContext, ctx),
        MoldyContext.profile_id == previous.profile_id,
        MoldyContext.main_generation == previous.main_generation,
        MoldyContext.main_conversation_id == previous.main_conversation_id,
        MoldyContext.purpose == "main",
        MoldyContext.checkpoint_id.is_(None),
        MoldyContext.branch_id.is_(None),
    )
    current = await db.scalar(
        select(MoldyContext)
        .where(
            *scope,
            MoldyContext.active.is_(True),
            MoldyContext.execution_conversation_id == destination,
        )
        .execution_options(populate_existing=True)
    )
    if not current or current.context_revision <= previous.context_revision:
        return None
    rotations = await db.scalar(
        select(func.count(MoldyContext.id)).where(
            *scope,
            MoldyContext.context_revision > previous.context_revision,
            MoldyContext.context_revision <= current.context_revision,
            select(MoldyRequest.id)
            .where(
                private_scope_predicate(MoldyRequest, ctx),
                MoldyRequest.operation == "session",
                MoldyRequest.target_id == previous.main_conversation_id,
                MoldyRequest.main_generation == previous.main_generation,
                MoldyRequest.execution_request_id == MoldyContext.execution_conversation_id,
            )
            .exists(),
        )
    )
    return current if rotations == current.context_revision - previous.context_revision else None


def self_history(ctx: OrgContext, *, lock: bool = False):
    evidence = (
        select(MoldyStep.id)
        .join(MoldyWork, MoldyWork.id == MoldyStep.work_id)
        .join(MoldyContext, MoldyContext.main_conversation_id == MoldyWork.conversation_id)
        .join(MoldyProfile, MoldyProfile.id == MoldyContext.profile_id)
        .where(
            private_scope_predicate(MoldyStep, ctx),
            private_scope_predicate(MoldyWork, ctx),
            private_scope_predicate(MoldyProfile, ctx),
            private_scope_predicate(MoldyContext, ctx),
            MoldyStep.independent_job_id == IndependentChatJob.id,
            MoldyStep.original_run_id == IndependentChatJob.parent_run_id,
            MoldyWork.execution_mode == "self",
            MoldyWork.operation == "task.start",
            MoldyWork.main_generation == MoldyProfile.main_generation,
            MoldyContext.main_generation == MoldyProfile.main_generation,
            MoldyContext.execution_conversation_id == IndependentChatJob.parent_conversation_id,
            MoldyProfile.main_conversation_id == MoldyWork.conversation_id,
            MoldyProfile.agent_id == IndependentChatJob.parent_agent_id,
            MoldyProfile.provision_state == "ready",
        )
        .correlate(IndependentChatJob)
    )
    if lock:
        evidence = evidence.with_for_update(read=True, nowait=True)
    return and_(
        IndependentChatJob.child_agent_id == IndependentChatJob.parent_agent_id,
        IndependentChatJob.origin == "user",
        evidence.exists(),
    )


async def eligible(db: AsyncSession, ctx: OrgContext, agent: Agent) -> bool:
    from app.async_tasks.targets import prepared_target_ids
    from app.authz.moldy_documents import approved_links
    from app.services.independent_jobs import jobs_allowed

    return bool(
        settings.independent_chat_jobs_enabled
        and agent.is_moldy_managed
        and agent.runtime_profile == "standard"
        and agent.identity_mode == "fixed"
        and agent.status == "active"
        and agent.archived_at is None
        and not (agent.tool_links or agent.mcp_tool_links or agent.workflow_links)
        and len(await approved_links(db, ctx, agent.skill_links)) == len(agent.skill_links)
        and (await effective_setting(db, MOLDY_MAIN, ctx)).value is True
        and await jobs_allowed(db, ctx, user_started=True)
        and await prepared_target_ids(db, ctx, [agent.id])
    )


async def verify_self_root(
    db: AsyncSession,
    ctx: OrgContext,
    parent: ConversationRun,
    root: Agent,
    job: IndependentChatJob | None,
) -> None:
    continued = bool(job and await continued_execution(db, ctx, parent.conversation_id))
    valid = await db.scalar(
        select(MoldyContext.id)
        .join(MoldyProfile, MoldyProfile.id == MoldyContext.profile_id)
        .where(
            private_scope_predicate(MoldyContext, ctx),
            private_scope_predicate(MoldyProfile, ctx),
            MoldyProfile.agent_id == root.id,
            MoldyProfile.provision_state == "ready",
            MoldyProfile.main_conversation_id == MoldyContext.main_conversation_id,
            MoldyContext.main_generation == MoldyProfile.main_generation,
            MoldyContext.execution_conversation_id == parent.conversation_id,
            MoldyContext.purpose == "main",
            MoldyContext.active.is_(not continued),
        )
    )
    if valid is None or root.user_id != ctx.user_id or not root.is_moldy_managed:
        raise conversation_not_found()
    if not await eligible(db, ctx, root):
        raise ConflictError("MOLDY_TASK_UNAVAILABLE", "이 설정으로는 별도 업무를 시작할 수 없어요.")
    if job is not None:
        step = await db.scalar(
            select(MoldyStep)
            .join(IndependentChatJob, IndependentChatJob.id == MoldyStep.independent_job_id)
            .where(
                IndependentChatJob.id == job.id,
                self_history(ctx),
                private_scope_predicate(MoldyStep, ctx),
            )
        )
        from app.conversation_gate.policy import current_web_ingress_policy

        policy = await current_web_ingress_policy(db, ctx.tenant_id)
        if (
            step is None
            or step.policy_ref not in policy.accepted_versions()
            or (policy.mode != "off" and not settings.conversation_gate_web_enabled)
        ):
            raise conversation_not_found()


async def verify_research_job(db: AsyncSession, ctx: OrgContext, job: IndependentChatJob) -> None:
    from app.authz.moldy_links import research_skills
    from app.conversation_gate.policy import current_web_ingress_policy
    from app.models.moldy import MoldyConfirmation
    from app.services.independent_jobs import independent_jobs_available, jobs_allowed

    policy = await current_web_ingress_policy(db, ctx.tenant_id)
    if (
        not independent_jobs_available()
        or not await jobs_allowed(db, ctx, user_started=True)
        or job.origin != "user"
        or (await effective_setting(db, MOLDY_MAIN, ctx)).value is not True
        or policy.mode != "off"
        and not settings.conversation_gate_web_enabled
    ):
        raise conversation_not_found()
    continued = bool(await continued_execution(db, ctx, job.parent_conversation_id))
    proof = await db.scalar(
        select(MoldyStep.id)
        .join(MoldyWork, MoldyWork.id == MoldyStep.work_id)
        .join(MoldyProfile, MoldyProfile.main_conversation_id == MoldyWork.conversation_id)
        .join(MoldyContext, MoldyContext.profile_id == MoldyProfile.id)
        .join(MoldyConfirmation, MoldyConfirmation.id == MoldyStep.args_ref)
        .where(
            private_scope_predicate(MoldyStep, ctx),
            private_scope_predicate(MoldyWork, ctx),
            private_scope_predicate(MoldyProfile, ctx),
            private_scope_predicate(MoldyConfirmation, ctx),
            private_scope_predicate(MoldyContext, ctx),
            MoldyContext.execution_conversation_id == job.parent_conversation_id,
            MoldyContext.main_generation == MoldyProfile.main_generation,
            MoldyContext.main_conversation_id == MoldyProfile.main_conversation_id,
            MoldyContext.purpose == "main",
            MoldyContext.active.is_(not continued),
            MoldyProfile.agent_id == job.parent_agent_id,
            MoldyProfile.main_generation == MoldyWork.main_generation,
            MoldyProfile.provision_state == "ready",
            MoldyWork.operation == "task.start",
            MoldyWork.execution_mode == "delegated",
            MoldyStep.policy_ref.in_(policy.accepted_versions()),
            MoldyStep.independent_job_id == job.id,
            MoldyStep.original_run_id == job.parent_run_id,
            MoldyConfirmation.target_id == job.child_agent_id,
            MoldyConfirmation.decision == "delegate",
        )
    )
    if not proof or not await research_skills(db, ctx, job.child_agent_id):
        raise conversation_not_found()
