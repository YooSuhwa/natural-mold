"""Who may give a skill the tool its agent lacks, and with what (detail view only)."""

from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import joinedload

from app.authz.agent_access import agents_permissions
from app.authz.org_context import OrgContext
from app.authz.service import AuthzService
from app.authz.skill_access import authorize_skill
from app.exceptions import AppError
from app.models.mcp_tool import McpTool
from app.models.tool import Tool
from app.schemas.tool_requirements import Requirement
from app.services.readiness_service import Readiness
from app.skills.catalog_bindings import attachable_tools, left_on, matching_tools


async def offer_tools(
    db: AsyncSession, authz: AuthzService, ctx: OrgContext, readiness: Readiness
) -> None:
    """An editor of the agent gets the tools to attach there. When attaching is not enough,
    an editor of the skill is sent to its screen. Everyone else only reads the notice, and so
    does everyone when the company turned off all the tools that could answer."""
    gaps = [
        (item, item.gap)
        for item in readiness.items
        if item.gap is not None and item.agent_id in readiness.visible
    ]
    if not gaps:
        return
    owners = {readiness.agent.id: readiness.agent.user_id}
    owners |= {
        link.sub_agent.id: link.sub_agent.user_id
        for link in readiness.agent.sub_agent_links
        if link.sub_agent is not None
    }
    agents = {item.agent_id for item, _ in gaps}
    editable = await agents_permissions(
        authz, ctx, [(agent, owners[agent] == ctx.user_id) for agent in agents]
    )
    for item, gap in gaps:
        rows = await attachable_tools(db, ctx, gap, authz)
        attach = rows is not None
        if rows is None:
            [(_, rows)] = await matching_tools(db, ctx, [gap.dependency], authz)
        usable = await left_on(db, ctx, rows)
        if rows and not usable:
            item.blocked_tools, item.missing_tools = item.missing_tools, []
        elif attach:
            if "can_edit" in editable.get(item.agent_id, []):
                item.action = {"type": "link_tool"}
                item.candidates = await _named(db, usable)
        elif item.id is not None and await _edits_skill(db, authz, ctx, item.id):
            item.action = {"type": "open_skill"}


async def _named(db: AsyncSession, rows: list[Requirement]) -> list[dict[str, str]]:
    ids = [row.target_id for row in rows]
    names = {tool.id: tool.name for tool in await db.scalars(select(Tool).where(Tool.id.in_(ids)))}
    remote = select(McpTool).where(McpTool.id.in_(ids)).options(joinedload(McpTool.server))
    names |= {tool.id: f"{tool.server.name} · {tool.name}" for tool in await db.scalars(remote)}
    return [
        {"kind": row.kind, "id": str(row.target_id), "name": names[row.target_id]} for row in rows
    ]


async def _edits_skill(
    db: AsyncSession, authz: AuthzService, ctx: OrgContext, skill_id: UUID
) -> bool:
    try:
        await authorize_skill(db, authz, ctx, skill_id, "can_edit")
    except AppError as error:
        if error.status not in (403, 404, 409):
            raise
        return False
    return True


__all__ = ["offer_tools"]
