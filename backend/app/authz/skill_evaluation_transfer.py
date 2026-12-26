from sqlalchemy import or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.authz.error_codes import authorization_error
from app.authz.org_context import OrgContext
from app.authz.scoping import private_scope_predicate
from app.database import skill_transfer_erasure
from app.models.skill import Skill
from app.models.skill_builder_session import utc_now_naive
from app.models.skill_evaluation import SkillEvaluationRun as Run
from app.services.skill_evaluation_worker_leader import claim_recovery
from app.services.skill_evaluation_worker_tenants import _open_evaluations
from app.skills.intake.evaluation_trials import TERMINAL, owned_runs
from app.skills.intake.maintenance import erase_run_payload


async def retire_evaluations(db: AsyncSession, ctx: OrgContext, skill: Skill) -> None:
    """Run only after transfer authorization, before changing the original owner."""
    owner = OrgContext(ctx.org_id, ctx.tenant_id, skill.user_id)
    locked = await db.scalar(
        select(Skill.id)
        .where(Skill.id == skill.id, private_scope_predicate(Skill, owner))
        .with_for_update()
    )
    if not locked:
        raise authorization_error("stale_version")
    open_jobs = _open_evaluations()
    parents = owned_runs(owner).where(
        Run.skill_id == skill.id,
        or_(
            Run.status.not_in(TERMINAL),
            Run.cleanup_pending,
            Run.id.in_(open_jobs),
            ((Run.kind == "agent") | (Run.run_config["v"].as_integer() == 2))
            & Run.run_config["payload_expired"].as_boolean().is_distinct_from(True),
        ),
    )
    rows = await db.execute(
        select(Run.id, Run.status, Run.cleanup_pending, Run.id.in_(open_jobs))
        .where(Run.id.in_(parents))
        .order_by(Run.id)
        .with_for_update()
    )
    found = False
    for run_id, status, cleanup, unsettled in rows:
        found = True
        if (
            cleanup
            or unsettled
            or status not in (*TERMINAL, "queued")
            or (status == "queued" and not await claim_recovery(db, run_id))
        ):
            raise authorization_error("transfer_blocked", {"skill_evaluations": [str(skill.id)]})
    if not found:
        return
    async with skill_transfer_erasure(db, owner) as scoped:
        query = (
            select(Run)
            .where(Run.id.in_(parents))
            .execution_options(populate_existing=True, yield_per=50)
        )
        async for run in await scoped.stream_scalars(query):
            if run.status == "queued":
                run.status = "cancelled"
                run.cancellation_reason = "evaluation_changed"
                run.cancellation_requested_at = run.completed_at = utc_now_naive()
            if run.kind == "agent" or (run.run_config or {}).get("v") == 2:
                await erase_run_payload(scoped, owner, run)
        await scoped.flush()
