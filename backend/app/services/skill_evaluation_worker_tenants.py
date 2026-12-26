"""Per-company restart reconcile of interrupted skill evaluation runs (plan 8.9, H-07).

The leader lists the companies that own interrupted runs in one platform session, then
fails each company's runs in that company's own session, one company at a time (a failing
company is logged and skipped). A run's company is its skill's company — the same rule the
worker uses for queue items; system skills (no company) use a platform session.
"""

from __future__ import annotations

import logging
import uuid
from collections.abc import Callable, Collection

from sqlalchemy import ColumnElement, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.authz.scoping import private_scope_predicate
from app.authz.skill_binding_scope import skill_child_parent
from app.database import SessionTenant, async_session, platform_session, tenant_session
from app.models.execution_contract import ExecutionRequest, Participant
from app.models.skill import Skill
from app.models.skill_evaluation import SkillEvaluationRun
from app.services.skill_evaluation_worker_leader import claim_recovery
from app.services.skill_evaluation_worker_state import (
    RUN_LIFECYCLE_OPTIONS,
    mark_failed,
    record_run_audit,
)

logger = logging.getLogger(__name__)

INTERRUPTED = (SkillEvaluationRun.kind == "answer") & SkillEvaluationRun.status.in_(
    ("running", "grading")
)


def company_session(
    tenant_id: uuid.UUID | None,
    user_id: uuid.UUID | None,
    *,
    maker: Callable[[], AsyncSession] | None = None,
) -> AsyncSession:
    """The skill's company session; a system skill (``None``) runs in platform scope."""
    if tenant_id is None:
        return platform_session("skill_evaluation.system_skill", maker=maker or async_session)
    return tenant_session(SessionTenant(tenant_id, user_id), maker=maker or async_session)


def company_filter(tenant_id: uuid.UUID | None) -> ColumnElement[bool]:
    owner = Skill.tenant_id.is_(None) if tenant_id is None else Skill.tenant_id == tenant_id
    return SkillEvaluationRun.skill_id.in_(select(Skill.id).where(owner))


def _pending_session(factory) -> AsyncSession:
    return platform_session("skill_evaluation.pending", maker=factory or async_session)


async def running_evaluations(factory):
    async with _pending_session(factory) as db:
        return (
            await db.execute(
                select(SkillEvaluationRun.id, SkillEvaluationRun.kind, Skill.tenant_id)
                .join(Skill, skill_child_parent(SkillEvaluationRun))
                .where(SkillEvaluationRun.status.in_(("running", "grading")))
            )
        ).all()


async def queued_evaluations(
    limit: int, factory, *, kind: str = "answer", exclude: Collection[uuid.UUID] = ()
):
    """Only persisted v2 queue identities. The worker reauthorizes before loading inputs."""
    async with _pending_session(factory) as db:
        return (
            await db.execute(
                select(SkillEvaluationRun.id, Skill.tenant_id, SkillEvaluationRun.user_id)
                .join(Skill, skill_child_parent(SkillEvaluationRun))
                .where(
                    SkillEvaluationRun.kind == kind,
                    SkillEvaluationRun.id.not_in(exclude),
                    SkillEvaluationRun.status == "queued",
                    Skill.tenant_id.is_not(None),
                    SkillEvaluationRun.cancellation_requested_at.is_(None),
                    SkillEvaluationRun.run_config["v"].as_integer() == 2,
                )
                .order_by(SkillEvaluationRun.created_at, SkillEvaluationRun.id)
                .limit(limit)
            )
        ).all()


async def interrupted_run_companies(db: AsyncSession) -> list[uuid.UUID | None]:
    rows = await db.execute(
        select(Skill.tenant_id)
        .join(SkillEvaluationRun, SkillEvaluationRun.skill_id == Skill.id)
        .where(INTERRUPTED)
        .distinct()
    )
    return sorted(rows.scalars().all(), key=lambda tenant_id: str(tenant_id or ""))


async def mark_interrupted_runs(
    db: AsyncSession, *, company: ColumnElement[bool] | None = None
) -> int:
    query = select(SkillEvaluationRun).options(RUN_LIFECYCLE_OPTIONS).where(INTERRUPTED)
    if company is not None:
        query = query.where(company)
    result = await db.execute(
        query.with_for_update(skip_locked=True).execution_options(
            autoflush=False, populate_existing=True
        )
    )
    count = 0
    for run in result.scalars():
        if not await claim_recovery(db, run.id):
            continue
        if not await mark_failed(db, run, "interrupted: process restarted"):
            continue
        count += 1
        await record_run_audit(
            db,
            run,
            "skill_evaluation.run_fail",
            outcome="failure",
            metadata={"reason": "worker_restart"},
        )
    await db.flush()
    return count


def _open_evaluations():
    return (
        select(Participant.job_id)
        .join(ExecutionRequest, ExecutionRequest.request_id == Participant.request_id)
        .where(Participant.run_source == "skill_evaluation", ExecutionRequest.state == "running")
    )


async def _drain_paid(db, factory, tenant_id, cancelled):
    from app.authz.org_context import OrgContext
    from app.services.execution_contract.evaluation import finish_evaluation

    jobs = (
        await db.execute(
            select(SkillEvaluationRun.id, Skill.org_id, SkillEvaluationRun.user_id)
            .join(Skill, skill_child_parent(SkillEvaluationRun))
            .where(
                SkillEvaluationRun.kind == "answer",
                INTERRUPTED | SkillEvaluationRun.id.in_(cancelled),
                Skill.tenant_id == tenant_id,
                Skill.org_id.is_not(None),
                SkillEvaluationRun.run_config["v"].as_integer() == 2,
            )
        )
    ).all()
    count = 0
    await db.commit()
    for job, org, user in jobs:
        ctx = OrgContext(org, tenant_id, user)
        async with tenant_session(ctx, maker=factory or async_session) as scoped:
            if not await claim_recovery(scoped, job):
                continue
            status = await scoped.scalar(
                select(SkillEvaluationRun.status)
                .join(Skill, skill_child_parent(SkillEvaluationRun))
                .where(
                    SkillEvaluationRun.id == job,
                    SkillEvaluationRun.kind == "answer",
                    private_scope_predicate(Skill, ctx),
                )
                .with_for_update(of=SkillEvaluationRun)
            )
            if status not in ("running", "grading", "cancelled"):
                continue
            actor = await scoped.scalar(
                _open_evaluations().where(
                    Participant.job_id == job,
                    Participant.tenant_id == tenant_id,
                    Participant.org_id == org,
                    Participant.caller_user_id == user,
                )
            )
            if status == "cancelled" and actor is None:
                continue
            if status != "cancelled":
                await mark_interrupted_runs(scoped, company=SkillEvaluationRun.id == job)
            if actor is not None:
                await finish_evaluation(scoped, ctx, job)
            await scoped.commit()
            count += 1
    return count


async def reconcile_interrupted_by_company(
    session_factory: Callable[[], AsyncSession] | None = None,
) -> int:
    async with platform_session(
        "skill_evaluation.reconcile", maker=session_factory or async_session
    ) as db:
        companies = set(await interrupted_run_companies(db))
        agent = await db.scalar(
            select(SkillEvaluationRun.id).where(SkillEvaluationRun.kind == "agent").limit(1)
        )
        cancelled: dict[uuid.UUID, list[uuid.UUID]] = {}
        for tenant, job in await db.execute(
            select(Skill.tenant_id, SkillEvaluationRun.id)
            .join(SkillEvaluationRun, SkillEvaluationRun.skill_id == Skill.id)
            .where(
                SkillEvaluationRun.kind == "answer",
                SkillEvaluationRun.status == "cancelled",
                SkillEvaluationRun.id.in_(_open_evaluations()),
            )
        ):
            if tenant:
                companies.add(tenant)
                cancelled.setdefault(tenant, []).append(job)
    count = 0
    for tenant_id in sorted(companies, key=str):
        try:
            async with company_session(tenant_id, None, maker=session_factory) as db:
                scope = company_filter(tenant_id)
                if tenant_id:
                    count += await _drain_paid(
                        db, session_factory, tenant_id, cancelled.get(tenant_id, [])
                    )
                    scope &= SkillEvaluationRun.run_config["v"].as_integer().is_distinct_from(2)
                count += await mark_interrupted_runs(db, company=scope)
                await db.commit()
        except Exception:
            logger.warning(
                "interrupted run reconcile failed tenant_id=%s", tenant_id, exc_info=True
            )
    if agent is not None:
        from app.skills.intake import agent_recovery

        count += await agent_recovery.recover_agents(session_factory or async_session)
    return count
