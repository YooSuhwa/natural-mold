"""Public view of an error's connection requirements before it leaves an HTTP route.

``can_view_config`` comes from the same batch check as readiness (``config_viewable``);
the resolver cannot know it. Any error that reaches the global handler without this
step is published conservatively (``can_view_config=False``).
"""

from __future__ import annotations

import logging
import uuid

from sqlalchemy.ext.asyncio import AsyncSession

from app.authz.conversation_agent_checks import current_authz
from app.authz.org_context import OrgContext
from app.credentials import connection_requirements as requirements
from app.exceptions import AppError

logger = logging.getLogger(__name__)


async def config_viewable_for(
    db: AsyncSession, context: OrgContext, agent_id: uuid.UUID | None
) -> bool:
    """Whether the viewer may read ``agent_id``'s configuration (readiness's judgement);
    ``False`` when it cannot be decided."""
    if agent_id is None:
        return False
    from app.services.chat.run_agents import get_run_agent_with_tools
    from app.services.readiness_service import config_viewable

    try:
        async with db.begin_nested():  # a failed check must not end the caller's transaction
            agent = await get_run_agent_with_tools(db, agent_id, context)
            return agent is not None and agent.id in await config_viewable(
                current_authz(), context, agent
            )
    except Exception:
        logger.warning("connection requirement visibility check failed", exc_info=True)
        return False


async def publish_for_agent(
    db: AsyncSession, context: OrgContext, agent_id: uuid.UUID | None, error: AppError
) -> AppError:
    if requirements.is_published(error) or not requirements.requirements_of(error):
        return error
    viewable = await config_viewable_for(db, context, agent_id)
    return requirements.publish(error, viewer_user_id=context.user_id, can_view_config=viewable)


__all__ = ["config_viewable_for", "publish_for_agent"]
