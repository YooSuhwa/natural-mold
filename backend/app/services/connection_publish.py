"""Public view of an error's connection requirements before it leaves an HTTP route.

``can_view_config`` comes from the same batch check as readiness (``config_viewable``);
the resolver cannot know it. Any error that reaches the global handler without this
step is published conservatively (``can_view_config=False``).
"""

from __future__ import annotations

import logging
import uuid
from collections.abc import Iterator
from typing import TYPE_CHECKING

from sqlalchemy.ext.asyncio import AsyncSession

from app.authz.conversation_agent_checks import current_authz
from app.authz.org_context import OrgContext
from app.credentials import connection_requirements as requirements
from app.exceptions import AppError

if TYPE_CHECKING:
    from app.models.agent import Agent

logger = logging.getLogger(__name__)


async def config_viewable_for(
    db: AsyncSession, context: OrgContext, agent_id: uuid.UUID | None
) -> requirements.ConfigVisibility:
    """The ``(type, id)`` of the resources linked to an agent of ``agent_id``'s run (it and
    its subagents) whose configuration the viewer may read (readiness's judgement, one per
    agent); ``False`` when it may read none or it cannot be decided.

    A subagent's tool is shown by the subagent's, and a kept item whose resource no agent
    of the run links any more (a removed subagent's) is not shown by anyone's."""
    if agent_id is None:
        return False
    from app.services.chat.run_agents import get_run_agent_with_tools
    from app.services.readiness_service import config_viewable

    try:
        async with db.begin_nested():
            agent = await get_run_agent_with_tools(db, agent_id, context)
            if agent is None:
                return False
            visible = await config_viewable(current_authz(), context, agent)
    except Exception:
        logger.warning("connection requirement visibility check failed", exc_info=True)
        return False
    tree = [agent, *(link.sub_agent for link in agent.sub_agent_links if link.sub_agent)]
    if not any(member.id in visible for member in tree):
        return False
    return frozenset(
        resource
        for member in tree
        if member.id in visible
        for resource in _linked_resources(member)
    )


def _linked_resources(agent: Agent) -> Iterator[tuple[str, str]]:
    """The ``(type, id)`` a connection requirement names for ``agent``'s own links."""
    for link in agent.tool_links:
        yield "tool", str(link.tool_id)
    for link in agent.mcp_tool_links:
        if link.mcp_tool is not None:
            yield "mcp_server", str(link.mcp_tool.server_id)
    for link in agent.skill_links:
        yield "skill", str(link.skill_id)


async def publish_for_agent(
    db: AsyncSession, context: OrgContext, agent_id: uuid.UUID | None, error: AppError
) -> AppError:
    if requirements.is_published(error) or not requirements.requirements_of(error):
        return error
    viewable = await config_viewable_for(db, context, agent_id)
    return requirements.publish(error, viewer_user_id=context.user_id, can_view_config=viewable)


__all__ = ["config_viewable_for", "publish_for_agent"]
