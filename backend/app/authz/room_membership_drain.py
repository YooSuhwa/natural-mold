"""Confirm dirty Room membership after authority changes have committed (R23)."""

from __future__ import annotations

import logging
from collections.abc import Collection
from datetime import UTC, datetime, timedelta
from heapq import nsmallest
from typing import TYPE_CHECKING
from uuid import UUID

from sqlalchemy import select, update
from sqlalchemy.orm import load_only

from app.models.room import Room
from app.services.room_membership import confirm_room_members

if TYPE_CHECKING:
    from app.authz.outbox import Sessions
    from app.authz.service_core import AuthzDecisions

logger = logging.getLogger(__name__)
_RETRY_DELAY = timedelta(seconds=5)
_BATCH_SIZE = 16


async def drain_room_memberships(
    sessions: Sessions,
    authz: AuthzDecisions,
    *,
    now: datetime | None = None,
    limit: int = _BATCH_SIZE,
    room_ids: Collection[UUID] | None = None,
) -> int:
    """Claim at most `limit` due rooms. Each attempt commits independently of the outbox."""
    if limit <= 0 or (room_ids is not None and not room_ids):
        return 0
    cutoff = now or datetime.now(UTC)
    oldest = (
        select(Room)
        .where(Room.membership_check_at <= cutoff)
        .options(load_only(Room.id, Room.org_id, Room.tenant_id))
        .order_by(Room.membership_check_at, Room.id)
        .limit(1)
        .with_for_update(skip_locked=True)
    )
    if room_ids is not None:
        # A synchronous request can wake an entire company. Leave room to skip busy
        # rows while keeping the parameter count bounded. The periodic scan has no ID filter.
        max_targets = min(limit * 4, 4096)
        if len(room_ids) > max_targets:
            room_ids = nsmallest(max_targets, room_ids)
        oldest = oldest.where(Room.id.in_(room_ids))
    attempted = 0
    for _ in range(limit):
        async with sessions() as db:
            room = await db.scalar(oldest)
            if room is None:
                break
            room_id = room.id
            try:
                async with db.begin_nested():
                    settled = await confirm_room_members(db, room, authz, now=now)
            except Exception as error:
                # The failed room's period writes roll back while the outer claim stays locked.
                logger.warning(
                    "room_membership_confirmation_failed", extra={"error": type(error).__name__}
                )
                settled = False
            due = None if settled else (now or datetime.now(UTC)) + _RETRY_DELAY
            await db.execute(
                update(Room)
                .where(Room.id == room_id)
                .values(membership_check_at=due, updated_at=Room.updated_at)
                .execution_options(synchronize_session=False)
            )
            await db.commit()
            attempted += 1
    return attempted
