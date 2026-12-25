from typing import Any, TypedDict
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.authz.org_context import OrgContext
from app.authz.service import AuthzService
from app.models.agent import AGENT_RUNTIME_PROFILE_STANDARD, Agent


class ImageOffer(TypedDict):
    batch_id: str
    digest: str
    cost: dict[str, Any]


async def image_choice(
    db: AsyncSession,
    context: OrgContext,
    run_id: UUID,
    choice: tuple[UUID, str] | None = None,
) -> ImageOffer | None:
    from app.chat_recovery.fence import RunOwnershipLost, fence_for_run
    from app.exceptions import ConflictError
    from app.models.conversation_run import ConversationRun
    from app.services.execution_contract.identity import ContractError
    from app.skills.execution import execution_plans as plans
    from app.skills.execution import skill_images as images

    run = await db.scalar(
        select(ConversationRun).filter_by(
            id=run_id,
            tenant_id=context.tenant_id,
            org_id=context.org_id,
            user_id=context.user_id,
            status="running",
            is_active=True,
        )
    )
    try:
        if run is None:
            raise ContractError("scope_changed")
        fence = fence_for_run(run)
        plans.require(fence.skill_policy_mode == "enforce")
        if choice:
            await images.preauthorize(db, fence, choice[0], context.user_id, choice[1])
            await db.commit()
            return None
        batch, bound, cost = await images.prepared_offer(db, fence, context.user_id)
        return {
            "batch_id": str(batch.batch_id),
            "digest": bound,
            "cost": {**cost, "action_index": 0},
        }
    except (ContractError, RunOwnershipLost) as exc:
        if choice:
            raise ConflictError(
                "skill_plan_changed", "요청 정보가 달라졌어요. 다시 확인해 주세요."
            ) from exc
        return None


async def lock_approval_agent(
    db: AsyncSession, authz: AuthzService, context: OrgContext, agent_id: UUID
) -> Agent:
    from app.authz.agent_access import is_owner
    from app.authz.agent_execution_scope import AgentExecutionTarget, load_agent_tree_for_execution
    from app.authz.agent_owner_settings import owner_only
    from app.error_codes import agent_not_found
    from app.services import agent_access_views

    agent = await agent_access_views.authorized_agent(db, authz, context, agent_id, "can_edit")
    if agent.runtime_profile != AGENT_RUNTIME_PROFILE_STANDARD:
        raise agent_not_found()
    if not is_owner(agent, context):
        raise owner_only(["tool_approval"])
    await load_agent_tree_for_execution(db, AgentExecutionTarget(agent_id, context, run=True))
    if not await db.scalar(
        select(Agent.id)
        .where(
            Agent.id == agent_id,
            Agent.tenant_id == context.tenant_id,
            Agent.org_id == context.org_id,
        )
        .with_for_update()
    ):
        raise agent_not_found()
    return agent
