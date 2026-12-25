"""Links an editor adds to someone else's agent start out asking (ADR-023).

A tool, MCP tool or skill carries an approval default its own owner chose. The agent's
owner did not choose it, so it must not lift the ask when their runs reach the new link:
the link gets an ``always`` setting on the agent, which the owner sees in the approval
table and may change. What the agent's owner owns, platform tools and read-only tools keep
following the usual defaults.
"""

from __future__ import annotations

from collections.abc import Iterable
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import joinedload

from app.approvals import overrides
from app.authz.agent_access import is_owner
from app.authz.org_context import OrgContext
from app.models.agent import Agent
from app.models.mcp_tool import McpTool
from app.models.skill import Skill
from app.models.tool import Tool
from app.tools.risk import ToolRiskLevel, risk_from_tool_config


async def ask_for_added(
    db: AsyncSession,
    agent: Agent,
    ctx: OrgContext,
    *,
    tool_ids: Iterable[UUID] = (),
    mcp_tool_ids: Iterable[UUID] = (),
    skill_ids: Iterable[UUID] = (),
) -> None:
    """Make what ``ctx``'s person newly linked to another person's agent ask first."""
    if is_owner(agent, ctx):
        return
    keys: list[str] = []
    with db.no_autoflush:
        if wanted := set(tool_ids):
            keys += [
                f"tool:{tool.id}"
                for tool in await db.scalars(select(Tool).where(Tool.id.in_(wanted)))
                if not tool.is_system
                and tool.user_id != agent.user_id
                and _acts({"definition_key": tool.definition_key, "name": tool.name})
            ]
        if wanted := set(mcp_tool_ids):
            query = (
                select(McpTool).where(McpTool.id.in_(wanted)).options(joinedload(McpTool.server))
            )
            keys += [
                f"mcp:{tool.id}"
                for tool in await db.scalars(query)
                if tool.server.user_id != agent.user_id
                and _acts(
                    {
                        "definition_key": "mcp",
                        "name": tool.name,
                        "mcp_tool_name": tool.name,
                        "mcp_server_url": tool.server.url,
                    }
                )
            ]
        if wanted := set(skill_ids):
            keys += [
                f"skill:{skill.id}"
                for skill in await db.scalars(select(Skill).where(Skill.id.in_(wanted)))
                if not skill.is_system and skill.user_id != agent.user_id
            ]
    if not keys:
        return
    scope = OrgContext(org_id=agent.org_id, tenant_id=agent.tenant_id, user_id=agent.user_id)
    row = await overrides.read(db, scope, agent.id)
    await overrides.write(db, scope, agent.id, row, {key: {"mode": "always"} for key in keys})


def _acts(config: dict[str, str]) -> bool:
    return risk_from_tool_config(config).risk_level != ToolRiskLevel.READ_ONLY
