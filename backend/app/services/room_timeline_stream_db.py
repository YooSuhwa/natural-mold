"""Body-free journal reads for one API replica, using its existing PostgreSQL listener."""

from __future__ import annotations

from typing import TYPE_CHECKING

from sqlalchemy import select, tuple_

from app.database import SessionTenant, tenant_session
from app.jobs import wake
from app.models.room import Room
from app.models.room_journal import RoomEvent
from app.services.room_journal import room_wake_key
from app.services.room_timeline_stream import (
    CheckAudience,
    RoomEventRef,
    RoomStreamKey,
    RoomTimelineHub,
)
from app.services.room_timeline_stream_capacity import RoomStreamCapacity

if TYPE_CHECKING:
    from app.services.room_timeline_observation import OutgoingGroup


async def journal_keys(key: RoomStreamKey, after: int, limit: int) -> tuple[RoomEventRef, ...]:
    """A shared reader has tenant/organization scope but represents no individual user."""
    async with tenant_session(SessionTenant(key.tenant_id)) as db:
        rows = await db.execute(
            select(RoomEvent.seq, RoomEvent.id)
            .where(
                RoomEvent.tenant_id == key.tenant_id,
                RoomEvent.org_id == key.org_id,
                RoomEvent.room_id == key.room_id,
                RoomEvent.seq > after,
            )
            .order_by(RoomEvent.seq)
            .limit(limit)
        )
        return tuple(RoomEventRef(seq, ident) for seq, ident in rows.tuples())


async def journal_watermarks(keys: tuple[RoomStreamKey, ...]) -> dict[RoomStreamKey, int]:
    tenant = keys[0].tenant_id
    if len(keys) > 64 or any(key.tenant_id != tenant for key in keys):
        raise ValueError("Expected at most 64 rooms of one tenant")
    async with tenant_session(SessionTenant(tenant)) as db:
        rows = await db.execute(
            select(Room.org_id, Room.id, Room.journal_seq).where(
                Room.tenant_id == tenant,
                Room.deleted_at.is_(None),
                tuple_(Room.org_id, Room.id).in_([(key.org_id, key.room_id) for key in keys]),
            )
        )
        return {RoomStreamKey(tenant, org, room): seq for org, room, seq in rows.tuples()}


def create_room_timeline_hub(
    check: CheckAudience, *, capacity: RoomStreamCapacity
) -> RoomTimelineHub[OutgoingGroup]:
    return RoomTimelineHub(
        read=journal_keys,
        check=check,
        capacity=capacity,
        read_watermarks=journal_watermarks,
        listen=lambda key: wake.Waiter(room_wake_key(key.room_id)),
        notify=lambda key: wake.wake_here(room_wake_key(key.room_id)),
    )
