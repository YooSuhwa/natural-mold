"""Filter Agent presentation links by their persisted resource parents."""

from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any, Final
from uuid import UUID

from sqlalchemy import and_, func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload, with_expression
from sqlalchemy.orm.attributes import set_committed_value
from sqlalchemy.orm.interfaces import LoaderOption
from sqlalchemy.orm.strategy_options import _AbstractLoad
from sqlalchemy.sql.elements import ColumnElement

from app.authz.attach_candidates import shared_attachable
from app.authz.org_context import OrgContext
from app.authz.private_actor import require_private_actor
from app.authz.runtime import runtime_authz
from app.authz.scoping import private_scope_predicate, resource_candidates
from app.models.agent import Agent
from app.models.agent_subagent import AgentSubAgentLink
from app.models.conversation import ROOM_SOURCE, Conversation
from app.models.mcp_server import McpServer
from app.models.mcp_tool import AgentMcpToolLink, McpTool
from app.models.skill import AgentSkillLink, Skill
from app.models.tool import AgentToolLink, Tool


@dataclass(frozen=True, slots=True)
class AgentPresentation:
    agent: Agent
    unread_count: int
    links: "AgentLinkView | None" = None


def personal_agent_activity_scope(context: OrgContext) -> ColumnElement[bool]:
    """A room assignment uses its requester's identity without becoming personal activity."""
    return and_(private_scope_predicate(Conversation, context), Conversation.source != ROOM_SOURCE)


def tool_link_scope(context: OrgContext) -> ColumnElement[bool]:
    return AgentToolLink.tool_id.in_(resource_candidates(select(Tool.id), Tool, context))


def mcp_link_scope(context: OrgContext) -> ColumnElement[bool]:
    return AgentMcpToolLink.mcp_tool_id.in_(
        select(McpTool.id)
        .join(McpServer, McpTool.server_id == McpServer.id)
        .where(private_scope_predicate(McpServer, context))
    )


def skill_link_scope(context: OrgContext) -> ColumnElement[bool]:
    return AgentSkillLink.skill_id.in_(
        select(Skill.id).where(private_scope_predicate(Skill, context))
    )


def sub_agent_link_scope(context: OrgContext) -> ColumnElement[bool]:
    return AgentSubAgentLink.sub_agent_id.in_(
        select(Agent.id).where(private_scope_predicate(Agent, context))
    )


@dataclass(frozen=True, slots=True)
class LinkKind:
    parent: Any
    target: Any
    scope: Callable[[OrgContext], ColumnElement[bool]]


LINK_KINDS: Final[dict[str, LinkKind]] = {
    "tool": LinkKind(AgentToolLink.agent_id, AgentToolLink.tool_id, tool_link_scope),
    "mcp_tool": LinkKind(AgentMcpToolLink.agent_id, AgentMcpToolLink.mcp_tool_id, mcp_link_scope),
    "skill": LinkKind(AgentSkillLink.agent_id, AgentSkillLink.skill_id, skill_link_scope),
    "agent": LinkKind(
        AgentSubAgentLink.parent_agent_id, AgentSubAgentLink.sub_agent_id, sub_agent_link_scope
    ),
}


@dataclass(frozen=True, slots=True)
class AgentLinkView:
    """The links to resources the agent's owner does not own, by kind: ``shared`` ones the
    viewer may attach themselves (shown), and ``hidden`` ones (only counted, never named).
    ``mine`` are the shown ones the viewer owns."""

    shared: dict[str, frozenset[UUID]] = field(default_factory=dict)
    hidden: dict[str, tuple[UUID, ...]] = field(default_factory=dict)
    mine: frozenset[UUID] = frozenset()

    def scope(self, kind: str, owner: OrgContext) -> ColumnElement[bool]:
        found = LINK_KINDS[kind]
        shown = self.shared.get(kind)
        owned = found.scope(owner)
        return or_(owned, found.target.in_(shown)) if shown else owned


async def agent_link_view(
    db: AsyncSession, agent_id: UUID, owner: OrgContext, viewer: OrgContext
) -> AgentLinkView:
    """What the agent answer shows of the links beyond its owner's own resources. The answer
    and the settings save share it, so a save keeps exactly what the screen left out. Empty
    outside enforce mode, where nothing shared can be attached."""
    if runtime_authz().mode != "enforce":
        return AgentLinkView()
    shared: dict[str, frozenset[UUID]] = {}
    hidden: dict[str, tuple[UUID, ...]] = {}
    mine: set[UUID] = set()
    root = select(Agent.id).where(Agent.id == agent_id, private_scope_predicate(Agent, owner))
    for name, kind in LINK_KINDS.items():
        with db.no_autoflush:
            rows = (
                await db.execute(
                    select(kind.target, kind.scope(viewer))
                    .where(kind.parent.in_(root), ~kind.scope(owner))
                    .order_by(kind.target)
                    .execution_options(autoflush=False)
                )
            ).all()
        if not rows:
            continue
        found = [target for target, _ in rows]
        mine.update(target for target, own in rows if own)
        shown = frozenset(await shared_attachable(db, viewer, name, found))
        shared[name] = shown
        hidden[name] = tuple(rid for rid in found if rid not in shown)
    return AgentLinkView(shared, hidden, frozenset(mine))


_LINK_ATTRS: Final = {
    "tool": ("tool_links", "tool_id"),
    "mcp_tool": ("mcp_tool_links", "mcp_tool_id"),
    "skill": ("skill_links", "skill_id"),
    "agent": ("sub_agent_links", "sub_agent_id"),
}


async def leave_out_hidden(
    db: AsyncSession, agent: Agent, owner: OrgContext, viewer: OrgContext
) -> bool:
    """Drop the links ``viewer`` may not see from a loaded ``agent`` a preview describes, and
    tell whether there were any. The stored links stay; the instance must not be saved."""
    view = await agent_link_view(db, agent.id, owner, viewer)
    for kind, hidden in view.hidden.items():
        name, target = _LINK_ATTRS[kind]
        kept = [link for link in getattr(agent, name) if getattr(link, target) not in hidden]
        set_committed_value(agent, name, kept)
    return any(view.hidden.values())


def projection_options(
    context: OrgContext, links: AgentLinkView | None = None
) -> tuple[LoaderOption, ...]:
    view = links or AgentLinkView()
    direct = _direct_options(context, AgentLinkView())
    return (
        *_direct_options(context, view),
        selectinload(Agent.sub_agent_links.and_(view.scope("agent", context)))
        .joinedload(AgentSubAgentLink.sub_agent)
        .options(*direct),
    )


def mcp_transport_status() -> _AbstractLoad:
    return with_expression(
        McpTool.unsupported_stdio, McpTool.server.has(McpServer.transport == "stdio")
    )


def _direct_options(context: OrgContext, view: AgentLinkView) -> tuple[_AbstractLoad, ...]:
    return (
        selectinload(Agent.model),
        selectinload(Agent.tool_links.and_(view.scope("tool", context))).selectinload(
            AgentToolLink.tool
        ),
        selectinload(Agent.mcp_tool_links.and_(view.scope("mcp_tool", context)))
        .selectinload(AgentMcpToolLink.mcp_tool)
        .options(mcp_transport_status()),
        selectinload(Agent.skill_links.and_(view.scope("skill", context))).selectinload(
            AgentSkillLink.skill
        ),
    )


async def load_agent_presentation(
    db: AsyncSession,
    agent_id: UUID,
    context: OrgContext,
    *,
    viewer: OrgContext | None = None,
    with_shared: bool = True,
) -> AgentPresentation | None:
    """Read current presentation links without changing persisted associations.

    ``viewer`` (default ``context``) scopes the unread count and the shared links; a shared
    agent is read in its owner's ``context`` once the route has authorized the viewer.
    ``with_shared=False`` (lists) leaves out the links beyond the owner's own resources.
    """
    with db.no_autoflush:
        await require_private_actor(db, context)
        links = (
            await agent_link_view(db, agent_id, context, viewer or context) if with_shared else None
        )
        agent = await db.scalar(
            select(Agent)
            .where(Agent.id == agent_id, private_scope_predicate(Agent, context))
            .options(*projection_options(context, links))
            .execution_options(autoflush=False, populate_existing=True)
        )
        if agent is not None:
            unread = await db.scalar(
                select(func.coalesce(func.sum(Conversation.unread_count), 0))
                .where(
                    Conversation.agent_id == agent_id,
                    personal_agent_activity_scope(viewer or context),
                )
                .execution_options(autoflush=False)
            )
            return AgentPresentation(agent, int(unread or 0), links)
    return None
