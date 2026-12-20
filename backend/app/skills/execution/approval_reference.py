"""Opaque skill approval references bound to the server's plan and run membership."""

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.authz.approval_scope import skill_approval_scope
from app.execution_digest import digest
from app.models.approval_request import ApprovalRequest
from app.models.skill_execution import SkillPlan, SkillPlanRun

_LETTERS = str.maketrans("0123456789abcdef", "ghijklmnopqrstuv")


def approval_reference(plan: SkillPlan) -> str:
    """Keep postal-code-like UUID and digest substrings out of scanned review fields."""
    binding = digest(["skill-approval-v1", str(plan.plan_id), plan.plan_digest, plan.call_id])
    return "skill-plan-" + binding.translate(_LETTERS)


async def waiting_plan(
    db: AsyncSession, row: ApprovalRequest, call_id: str, reference: object
) -> SkillPlan | None:
    plan = await db.scalar(
        select(SkillPlan)
        .join(SkillPlanRun, SkillPlanRun.plan_id == SkillPlan.plan_id)
        .where(
            skill_approval_scope(row, call_id),
            SkillPlan.decision == "ASK",
            SkillPlan.state == "waiting",
        )
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    if plan is None:
        return None
    if isinstance(reference, str) and reference == approval_reference(plan):
        return plan
    if isinstance(reference, list) and reference == [str(plan.plan_id), plan.plan_digest]:
        return plan
    return None
