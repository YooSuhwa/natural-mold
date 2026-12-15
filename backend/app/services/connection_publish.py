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
    """Whether the viewer may read the configuration of ``agent_id`` and its subagents
    (readiness's judgement, one per agent); ``False`` when it cannot be decided.

    When the parent's and a subagent's differ, the resources linked to the agents whose
    configuration the viewer may read: a subagent's tool is shown by the subagent's."""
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
    shown = [member.id in visible for member in tree]
    if all(shown) or not any(shown):
        return shown[0]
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
