"""Per-company restart reconcile of interrupted skill evaluation runs (plan 8.9, H-07).

The leader lists the companies that own interrupted runs in one platform session, then
fails each company's runs in that company's own session, one company at a time (a failing
company is logged and skipped). A run's company is its skill's company — the same rule the
worker uses for queue items; system skills (no company) use a platform session.
"""

from __future__ import annotations

import logging
import uuid
from collections.abc import Callable

from sqlalchemy import ColumnElement, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.database import SessionTenant, async_session, platform_session, tenant_session
from app.models.skill import Skill
from app.models.skill_evaluation import SkillEvaluationRun
from app.services.skill_evaluation_worker_state import (
    RUN_LIFECYCLE_OPTIONS,
    mark_failed,
    record_run_audit,
)

logger = logging.getLogger(__name__)

INTERRUPTED = SkillEvaluationRun.status.in_(("running", "grading"))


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
    result = await db.execute(query.execution_options(autoflush=False))
    rows = list(result.scalars().all())
    for run in rows:
        await mark_failed(db, run, "interrupted: process restarted")
        await record_run_audit(
            db,
            run,
            "skill_evaluation.run_fail",
            outcome="failure",
            metadata={"reason": "worker_restart"},
        )
    await db.flush()
    return len(rows)


async def _drain_paid(db, factory, tenant_id):
    from app.authz.org_context import OrgContext
    from app.authz.skill_binding_scope import skill_child_parent
    from app.models.execution_contract import Participant
    from app.services.execution_contract.evaluation import finish_evaluation

    jobs = (
        await db.execute(
            select(SkillEvaluationRun.id, Skill.org_id, SkillEvaluationRun.user_id)
            .join(Skill, skill_child_parent(SkillEvaluationRun))
            .where(
                INTERRUPTED,
                Skill.tenant_id == tenant_id,
                Skill.org_id.is_not(None),
                SkillEvaluationRun.run_config["v"].as_integer() == 2,
            )
        )
    ).all()
    count = 0
    for job, org, user in jobs:
        ctx = OrgContext(org, tenant_id, user)
        async with tenant_session(ctx, maker=factory or async_session) as scoped:
            actor = await scoped.scalar(
                select(Participant.participant_id).filter_by(
                    job_id=job,
                    run_source="skill_evaluation",
                    tenant_id=tenant_id,
                    org_id=org,
                    caller_user_id=user,
                )
            )
            if actor is None:
                continue
            updated = await mark_interrupted_runs(scoped, company=SkillEvaluationRun.id == job)
            if updated:
                await finish_evaluation(scoped, ctx, job)
                await scoped.commit()
                count += updated
    return count


async def reconcile_interrupted_by_company(
    session_factory: Callable[[], AsyncSession] | None = None,
) -> int:
    async with platform_session(
        "skill_evaluation.reconcile", maker=session_factory or async_session
    ) as db:
        companies = await interrupted_run_companies(db)
    count = 0
    for tenant_id in companies:
        try:
            async with company_session(tenant_id, None, maker=session_factory) as db:
                if tenant_id:
                    count += await _drain_paid(db, session_factory, tenant_id)
                count += await mark_interrupted_runs(db, company=company_filter(tenant_id))
                await db.commit()
        except Exception:
            logger.warning(
                "interrupted run reconcile failed tenant_id=%s", tenant_id, exc_info=True
            )
    return count
