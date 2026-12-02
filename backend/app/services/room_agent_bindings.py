"""Lifecycle of the live agent reference behind a Room roster entry."""

from uuid import UUID

from sqlalchemy import update
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.room import RoomAgent


async def retire_room_agent(
    db: AsyncSession, *, agent_id: UUID, org_id: UUID, tenant_id: UUID
) -> None:
    """End existing invitations while retaining their role and admission snapshots."""
    await db.execute(
        update(RoomAgent)
        .where(
            RoomAgent.agent_id == agent_id,
            RoomAgent.org_id == org_id,
            RoomAgent.tenant_id == tenant_id,
        )
        .values(agent_id=None)
    )
