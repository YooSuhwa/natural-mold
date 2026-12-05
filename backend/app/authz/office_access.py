"""Installation and rollout settings for the office entry points."""

from sqlalchemy.ext.asyncio import AsyncSession

from app.authz.org_context import OrgContext
from app.authz.room_access import room_not_found
from app.feature_settings import PROJECTS_ROOMS, ROOM_OFFICE, decide, load_stored


async def office_writable(db: AsyncSession, actor: OrgContext) -> bool:
    """Resolve office availability. The caller still authorizes the actual room and operation."""
    stored = await load_stored(db, actor)
    rooms = decide(PROJECTS_ROOMS, stored)
    if rooms.reason == "operator_stop" or decide(ROOM_OFFICE, stored).value is not True:
        raise room_not_found()
    return rooms.value is True
