"""Whether the tools and skills that a run was pinned to may still be used, for one who reads again
what was written with them. Each has to be there and switched on, and its account has to have the
right to it now. That it was changed, or that the agent goes on without it, takes nothing away."""

from collections.abc import Collection
from dataclasses import dataclass
from typing import Final
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import joinedload

from app.agent_runtime.identity import AGENT_IDENTITY_FIXED
from app.authz import denials
from app.authz.attach_candidates import ATTACH_PERMISSIONS
from app.authz.broken_links import INCLUDE_BROKEN
from app.authz.client import AuthzUnavailable
from app.authz.conversation_agent_checks import current_authz
from app.authz.org_context import OrgContext
from app.authz.principal import Principal
from app.authz.run_decisions import batch_decide
from app.authz.skill_execution_pins import skill_usable
from app.authz.tool_blocks import blocked_tool_ids
from app.authz.tool_definitions import DefinitionPin
from app.guardrails.policy import resolve_tool_risk
from app.models.agent import Agent
from app.models.mcp_server import McpServer
from app.models.mcp_tool import AgentMcpToolLink, McpTool
from app.models.skill import AgentSkillLink, Skill
from app.models.tool import AgentToolLink, Tool
from app.skills.runtime_dict import to_runtime_dict
from app.tools.keys import ToolRef, server_key, skill_ref

_LINKS: Final = {
    "tool": (Tool, AgentToolLink, AgentToolLink.tool_id),
    "mcp": (McpTool, AgentMcpToolLink, AgentMcpToolLink.mcp_tool_id),
    "skill": (Skill, AgentSkillLink, AgentSkillLink.skill_id),
}


@dataclass(frozen=True, slots=True)
class _Used:
    kind: str
    row: Tool | McpTool | Skill
    link: str | None
    """The state of its link to the agent, if it is still attached."""

    @property
    def holder(self) -> Tool | McpServer | Skill:
        return self.row.server if isinstance(self.row, McpTool) else self.row

    @property
    def platform(self) -> bool:
        return self.holder.is_system and self.holder.org_id is self.holder.tenant_id is None

    def on(self, ctx: OrgContext) -> bool:
        ours = (self.holder.tenant_id, self.holder.org_id) == (ctx.tenant_id, ctx.org_id)
        off = isinstance(self.row, Tool | McpTool) and not self.row.enabled
        refused = getattr(self.holder, "registration_state", None) == "rejected"
        return (ours or self.platform) and self.link != "broken" and not off and not refused

    @property
    def refs(self) -> list[ToolRef]:
        """What the company may have switched it off by."""
        row = self.row
        if isinstance(row, Skill):
            return [skill_ref(to_runtime_dict(row))]
        if isinstance(row, McpTool):
            return [ToolRef(f"mcp:{row.id}", row.name, server_key(row.server_id))]
        return [ToolRef(key, row.name) for key in (f"tool:{row.id}", row.definition_key)]


async def still_usable(
    db: AsyncSession,
    ctx: OrgContext,
    agent_id: UUID,
    account: UUID,
    pins: Collection[DefinitionPin],
) -> bool:
    """``account``: whose connections the run used. An authority that does not answer raises."""
    ids = {kind: {pin.resource_id for pin in pins if pin.kind == kind} for kind in _LINKS}
    used = [one for kind in _LINKS for one in await _read(db, agent_id, kind, ids[kind])]
    if len(used) < sum(map(len, ids.values())) or not all(one.on(ctx) for one in used):
        return False
    company = await resolve_tool_risk(db, ctx.tenant_id, "standard") if used else None
    if company and any(company.switched_off(ref) for one in used for ref in one.refs):
        return False
    if await blocked_tool_ids(db, ctx.org_id, ctx.user_id, ids["mcp"]):
        return False
    if not await _permitted(db, ctx, agent_id, account, used):
        return False
    for pin in pins:
        if pin.kind == "skill" and not await skill_usable(db, ctx, account, agent_id, pin):
            return False
    return True


async def _read(db: AsyncSession, agent_id: UUID, kind: str, ids: Collection[UUID]) -> list[_Used]:
    if not ids:
        return []
    model, link, target = _LINKS[kind]
    query = (
        select(model, link.link_status)
        .outerjoin(link, (target == model.id) & (link.agent_id == agent_id))
        .where(model.id.in_(ids))
        .execution_options(populate_existing=True, **{INCLUDE_BROKEN: True})
    )
    if model is McpTool:
        query = query.options(joinedload(McpTool.server))
    return [_Used(kind, row, status) for row, status in await db.execute(query)]


async def _permitted(
    db: AsyncSession, ctx: OrgContext, agent_id: UUID, account: UUID, used: Collection[_Used]
) -> bool:
    """As a run is planned (``RuntimeAccessPlanner``): the account needs nothing for its own, and
    an agent with a fixed account nothing for what is attached to it. The account is asked for
    the rest."""
    authz = current_authz()
    identity = await db.scalar(select(Agent.identity_mode).where(Agent.id == agent_id))
    asked = []
    for one in used:
        attached = one.link is not None and identity == AGENT_IDENTITY_FIXED
        if one.holder.user_id == account or (attached and not one.platform):
            continue
        name = "mcp_tool" if one.kind == "mcp" else one.kind
        if authz.enforces(name):
            asked.append((ATTACH_PERMISSIONS[name], f"{name}:{one.row.id}"))
        elif not one.platform:
            return False
    if not asked:
        return True
    try:
        answers = await batch_decide(authz, Principal("user", account, ctx.org_id), asked)
    except AuthzUnavailable as error:
        raise denials.authz_unavailable() from error
    return all(answers.values())
