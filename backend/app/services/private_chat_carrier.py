"""Create one internal runtime agent for each caller and purpose."""

from uuid import UUID, uuid5

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.authz.org_context import OrgContext
from app.authz.resource_lifecycle import LifecycleChange, on_resource_created
from app.authz.service import AuthzService
from app.error_codes import conversation_not_found, system_llm_not_configured
from app.models.agent import Agent
from app.models.model import Model


def carrier_id(context: OrgContext, purpose: str) -> UUID:
    return uuid5(context.org_id, f"moldy/{purpose}/{context.user_id}")


async def ensure_carrier(
    db: AsyncSession,
    context: OrgContext,
    authz: AuthzService,
    *,
    agent_id: UUID,
    runtime_profile: str,
    name: str,
    prompt: str,
) -> tuple[Agent, LifecycleChange]:
    carrier = await db.get(Agent, agent_id)
    if carrier is not None:
        if carrier.runtime_profile != runtime_profile or (
            carrier.user_id,
            carrier.org_id,
            carrier.tenant_id,
        ) != (context.user_id, context.org_id, context.tenant_id):
            raise conversation_not_found()
        return carrier, LifecycleChange()
    model_id = await db.scalar(
        select(Model.id)
        .where(Model.tenant_id.is_(None))
        .order_by(Model.created_at, Model.id)
        .limit(1)
    )
    if model_id is None:
        raise system_llm_not_configured()
    carrier = Agent(
        id=agent_id,
        user_id=context.user_id,
        org_id=context.org_id,
        tenant_id=context.tenant_id,
        name=name,
        system_prompt=prompt,
        model_id=model_id,
        runtime_profile=runtime_profile,
    )
    db.add(carrier)
    await db.flush()
    return carrier, await on_resource_created(db, carrier, mode=authz.mode)
