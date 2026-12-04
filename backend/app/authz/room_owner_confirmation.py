"""Revalidate the owner's live Room path and the period confirmed for that path."""

from datetime import UTC, datetime
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import load_only

from app.authz.room_access import room_not_found
from app.authz.room_membership import confirmed_periods, room_member_paths, source_confirmed
from app.models.room import Room


async def current_room_owner(
    db: AsyncSession, *, tenant_id: UUID, org_id: UUID, room_id: UUID, user_id: UUID
) -> Room:
    owners = room_member_paths(
        tenant_id, org_id, datetime.now(UTC), room_id=room_id, include_shared=False
    ).subquery()
    room = await db.scalar(
        select(Room)
        .join(owners, owners.c.room_id == Room.id)
        .where(owners.c.user_id == user_id)
        .options(
            load_only(Room.id, Room.tenant_id, Room.org_id, Room.user_id, Room.membership_check_at)
        )
        .execution_options(populate_existing=True)
    )
    if room is None:
        raise room_not_found()
    return room


async def room_owner_witnessed(db: AsyncSession, room: Room, user_id: UUID) -> bool:
    stamp = datetime.now(UTC)
    owners = room_member_paths(
        room.tenant_id, room.org_id, stamp, room_id=room.id, include_shared=False
    ).subquery()
    periods = confirmed_periods(room.tenant_id, room.org_id, room.id, stamp).subquery()
    evidence = await db.scalar(
        select(periods.c.confirmed_sources)
        .join_from(owners, periods, periods.c.user_id == owners.c.user_id)
        .where(owners.c.user_id == user_id)
    )
    return evidence is not None and source_confirmed(evidence, "owner", user_id, stamp)
