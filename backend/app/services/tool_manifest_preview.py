"""The settings preview of the tool information block (4-4).

The block a chat run of the agent, started now by the person looking at its settings,
would attach after the saved instructions (``tool_manifest.build_tool_manifest_prompt``).
Connections differ per person, so it is computed for the viewer: their own connections for
a ``per_user`` agent, the owner's for a ``fixed`` one, exactly as their run resolves them.
It resolves read-only (no token is refreshed and no connection makes it fail, 4-A5),
reaches no MCP server and pins nothing on any run.
"""

from __future__ import annotations

import uuid
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from app.agent_runtime.identity import AgentRunSource, resolve_agent_run_identity
from app.agent_runtime.skill_tool_dependencies import build_skill_dependency_tool_configs
from app.agent_runtime.tool_manifest import preview_tool_manifest
from app.authz.org_context import OrgContext
from app.authz.service import AuthzService
from app.config import settings
from app.guardrails.policy import resolve_tool_risk
from app.guardrails.tool_risk import skills_on
from app.models.agent import Agent
from app.models.organization import Tenant
from app.services.authorized_runtime import prepare_authorized_runtime
from app.services.company_execution_settings import (
    company_resolved_policy,
    company_runtime_settings,
)


def _skill_tool_configs(
    agent_skills: list[dict[str, Any]],
    tools_config: list[dict[str, Any]],
    *,
    agent_id: uuid.UUID,
    context: OrgContext,
) -> list[dict[str, Any]]:
    """The tools the agent's skills bring, as the run adds them (none when the run itself
    would refuse them)."""
    try:
        return build_skill_dependency_tool_configs(
            agent_skills=agent_skills,
            existing_tool_configs=tools_config,
            user_id=str(context.user_id),
            agent_id=str(agent_id),
            org_id=str(context.org_id),
            tenant_id=str(context.tenant_id),
        )
    except ValueError:
        return []


async def tool_manifest_preview(
    db: AsyncSession,
    agent: Agent,
    context: OrgContext,
    authz: AuthzService,
    *,
    names: list[str] | None = None,
) -> str:
    """The block for ``agent`` (loaded with its runtime links), ``""`` when the run would
    attach none (no tool of its own, or ``tool_manifest_prompt_enabled`` off). The caller
    has already checked that the viewer may read the agent's settings. As a new chat's run
    does, it leaves out the skills the company switched off and follows the runtime policy
    the new conversation would take (``company_resolved_policy``)."""
    if not settings.tool_manifest_prompt_enabled:
        return ""
    identity = resolve_agent_run_identity(
        agent_id=agent.id,
        agent_owner_user_id=agent.user_id,
        runtime_name=agent.runtime_name,
        identity_mode=agent.identity_mode,
        source=AgentRunSource.CHAT,
        caller_user_id=context.user_id,
    )
    runtime = await prepare_authorized_runtime(
        agent,
        path="chat",
        context=context,
        db=db,
        identity=identity,
        authz=authz,
        preview=True,
    )
    company = await resolve_tool_risk(db, context.tenant_id, agent.runtime_profile)
    tools_config = [
        *runtime.tools_config,
        *_skill_tool_configs(
            skills_on(company, runtime.agent_skills) or [],
            runtime.tools_config,
            agent_id=agent.id,
            context=context,
        ),
    ]
    tenant = await db.get_one(Tenant, context.tenant_id)
    policy = company_resolved_policy(agent.runtime_policy, company_runtime_settings(tenant))
    return preview_tool_manifest(
        tools_config,
        runtime.connection_skipped,
        tool_risk=company,
        stored_policy=policy.source == "stored",
        names=names,
    )


__all__ = ["tool_manifest_preview"]
