"""Reconcile the rooms touched by a change to the account directory (R23)."""

from collections import defaultdict
from collections.abc import Sequence
from datetime import datetime
from uuid import UUID

from sqlalchemy import Select, and_, or_, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import load_only
from sqlalchemy.sql.elements import ColumnElement

from app.authz.outbox import TupleOp
from app.models.authz import ResourceGrant
from app.models.organization_group import GroupMember
from app.models.room import Room, RoomMemberPeriod
from app.services.room_membership import reconcile_room_members


async def _reconcile(db: AsyncSession, rooms: Select[tuple[Room]], now: datetime | None) -> None:
    # Membership and grant writers take the organization lock before the room locks.
    rooms = rooms.options(load_only(Room.id, Room.org_id, Room.tenant_id)).order_by(Room.id)
    for room in await db.scalars(rooms):
        await reconcile_room_members(db, room, now=now)


async def sync_room_boundaries(
    db: AsyncSession, tenant_id: UUID, *, org_id: UUID | None = None
) -> None:
    """Archive/suspension keeps the directory tuples but ends effective room access."""
    await db.flush()
    rooms = select(Room).where(Room.tenant_id == tenant_id, Room.deleted_at.is_(None))
    if org_id is not None:
        rooms = rooms.where(Room.org_id == org_id)
    await _reconcile(db, rooms, None)


def candidate_user_rooms(
    tenant_id: UUID, users: set[UUID] | Select[tuple[UUID]]
) -> ColumnElement[bool]:
    """Prior periods as well as current ownership/direct/group paths (exit and entry)."""
    gm, p, g = GroupMember, RoomMemberPeriod, ResourceGrant
    groups = select(gm.group_id).where(gm.tenant_id == tenant_id, gm.user_id.in_(users))
    grants = select(g.resource_id).where(
        g.tenant_id == tenant_id,
        g.resource_type == "room",
        g.state == "active",
        or_(
            and_(g.principal_type == "user", g.principal_id.in_(users)),
            and_(g.principal_type == "group", g.principal_id.in_(groups)),
        ),
    )
    periods = select(p.room_id).where(
        p.tenant_id == tenant_id, p.user_id.in_(users), p.ended_at.is_(None)
    )
    return or_(Room.user_id.in_(users), Room.id.in_(grants), Room.id.in_(periods))


async def sync_room_membership_changes(
    db: AsyncSession, tenant_id: UUID, ops: Sequence[TupleOp], *, now: datetime
) -> None:
    """An organization/company member's admission or a group's effective membership changed."""
    groups: set[UUID] = set()
    users_by_org: dict[UUID | None, set[UUID]] = defaultdict(set)
    for op in ops:
        item = op.tuple
        if item.relation != "member" or not item.user.startswith("user:"):
            continue
        kind, _, target = item.object.partition(":")
        if kind == "group":
            groups.add(UUID(target))
        elif kind == "organization":
            users_by_org[UUID(target)].add(UUID(item.user[5:]))
        elif item.object == f"tenant:{tenant_id}":
            users_by_org[None].add(UUID(item.user[5:]))

    candidates = []
    for org_id, users in users_by_org.items():
        match = candidate_user_rooms(tenant_id, users)
        candidates.append(match if org_id is None else and_(Room.org_id == org_id, match))
    if groups:
        g = ResourceGrant
        candidates.append(
            Room.id.in_(
                select(g.resource_id).where(
                    g.tenant_id == tenant_id,
                    g.resource_type == "room",
                    g.state == "active",
                    g.principal_type == "group",
                    g.principal_id.in_(groups),
                )
            )
        )
    if candidates:
        rooms = select(Room).where(
            Room.tenant_id == tenant_id, Room.deleted_at.is_(None), or_(*candidates)
        )
        await _reconcile(db, rooms, now)
