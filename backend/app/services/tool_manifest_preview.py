"""The settings preview of a run that the person looking at an agent would start now.

Connections differ per person, so it is computed for the viewer: their own connections for
a ``per_user`` agent, the owner's for a ``fixed`` one, exactly as their run resolves them.
It resolves read-only (no token is refreshed and no connection makes it fail, 4-A5),
reaches no MCP server and pins nothing on any run.
"""

from __future__ import annotations

from sqlalchemy.ext.asyncio import AsyncSession

from app.agent_runtime.identity import AgentRunSource, resolve_agent_run_identity
from app.authz.org_context import OrgContext
from app.authz.service import AuthzService
from app.config import settings
from app.guardrails.policy import resolve_tool_risk
from app.models.agent import Agent
from app.services.authorized_runtime import prepare_authorized_runtime
from app.services.run_preview import RunPreview, preview_run


async def run_preview(
    db: AsyncSession,
    agent: Agent,
    context: OrgContext,
    authz: AuthzService,
    *,
    saved: bool = True,
    trigger: bool = False,
    excluded: list[dict[str, str]] | None = None,
) -> RunPreview | None:
    """The run of ``agent`` (loaded with its runtime links), ``None`` for a schedule of an agent
    that is someone else's: it would run as its owner. The caller has already checked that the
    viewer may read the agent's settings."""
    if trigger and agent.user_id != context.user_id:
        if excluded is not None:
            excluded.append({"reason": "identity_changed"})
        return None
    identity = (
        None
        if trigger
        else resolve_agent_run_identity(
            agent_id=agent.id,
            agent_owner_user_id=agent.user_id,
            runtime_name=agent.runtime_name,
            identity_mode=agent.identity_mode,
            source=AgentRunSource.CHAT,
            caller_user_id=context.user_id,
        )
    )
    runtime = await prepare_authorized_runtime(
        agent,
        path="trigger" if trigger else "chat",
        context=context,
        db=db,
        identity=identity,
        authz=authz,
        preview=True,
    )
    if excluded is not None:
        excluded.extend(item.as_dict() for item in runtime.plan.excluded)
        if runtime.connection_skipped:
            excluded.append({"reason": "connection_unavailable"})
    return await preview_run(
        db,
        agent,
        context,
        authz,
        company=await resolve_tool_risk(db, context.tenant_id, agent.runtime_profile),
        runtime=runtime,
        saved=saved,
        trigger=trigger,
        excluded=excluded,
    )


async def tool_manifest_preview(
    db: AsyncSession, agent: Agent, context: OrgContext, authz: AuthzService
) -> str:
    """The section that names the service behind each tool, ``""`` when the run would attach none
    (no tool of its own, or ``tool_manifest_prompt_enabled`` off)."""
    if not settings.tool_manifest_prompt_enabled:
        return ""
    run = await run_preview(db, agent, context, authz)
    return run.services if run else ""


__all__ = ["run_preview", "tool_manifest_preview"]
