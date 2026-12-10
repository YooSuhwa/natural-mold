"""Static eligibility for agent-started background work, which needs a prepared lease."""

from collections.abc import Collection
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.agent_runtime.lease_model_factory import SUPPORTED_PROVIDERS
from app.agent_runtime.middleware_registry import DEEPAGENT_BUILTIN_TYPES, provider_middleware_types
from app.agent_runtime.prepared_run_input_policy import configured_middleware_types
from app.authz.org_context import OrgContext
from app.models.agent import Agent
from app.models.model import Model


async def prepared_target_ids(
    db: AsyncSession, context: OrgContext, candidates: Collection[UUID]
) -> set[UUID]:
    """Filter already authorized candidates, without constructing clients or reading credentials.

    The ordinary synchronous subagent may execute provider or configured middleware that
    owns a network client. The independent task's lease can only send through its own
    transport. Never drop that middleware to make the task runnable.
    """
    if not candidates:
        return set()
    rows = await db.execute(
        select(
            Agent.id,
            Model.provider,
            Agent.model_params,
            Agent.model_fallback_list,
            Agent.middleware_configs,
            Agent.runtime_policy,
        )
        .join(Model, Model.id == Agent.model_id)
        .where(
            Agent.id.in_(candidates),
            Agent.tenant_id == context.tenant_id,
            Agent.org_id == context.org_id,
            Agent.runtime_profile == "standard",
        )
    )
    return {
        agent_id
        for agent_id, provider, params, fallbacks, middleware, policy in rows
        if policy is not None
        and not fallbacks
        and provider in SUPPORTED_PROVIDERS
        and not provider_middleware_types(provider)
        and not configured_middleware_types(middleware, DEEPAGENT_BUILTIN_TYPES)
        and "recursion_limit" not in (params or {})
    }
