"""Wake confirmed or previously denied rooms on a graph change affecting can_view."""

from collections import defaultdict
from collections.abc import Iterable
from datetime import UTC, datetime
from itertools import batched
from uuid import UUID

from sqlalchemy import and_, or_, select, update
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.sql.elements import ColumnElement

from app.authz.room_membership_sync import candidate_user_rooms
from app.authz.tuple_types import RelationTuple
from app.models.organization import Organization
from app.models.organization_group import Group, GroupMember
from app.models.room import Room, RoomMemberPeriod


def _ref(value: str) -> tuple[str, UUID | None]:
    kind, _, key = value.partition(":")
    try:
        return kind, UUID(key.removesuffix("#member"))
    except ValueError:
        return kind, None


async def wake_projected_room_memberships(
    db: AsyncSession, tuples: Iterable[RelationTuple], *, now: datetime | None = None
) -> list[UUID]:
    """Called only for landed tuples, including drift repairs with no new SQL mutation.

    The organization boundary inherits builder/admin and both the boundary and the
    room role can inherit a group's members. Resolve current SQL paths to discover
    an eligible user even when their previous period already ended.
    """
    rooms: set[UUID] = set()
    org_users: dict[UUID, set[UUID]] = defaultdict(set)
    org_groups: dict[UUID, set[UUID]] = defaultdict(set)
    group_users: dict[UUID, set[UUID]] = defaultdict(set)
    for item in tuples:
        kind, target = _ref(item.object)
        if target is None:
            continue
        if kind == "room" and item.relation in {"org", "owner", "manager", "editor", "member"}:
            rooms.add(target)
        elif kind == "organization" and item.relation in {"member", "builder", "admin"}:
            source, principal = _ref(item.user)
            if principal is not None:
                if source == "user":
                    org_users[target].add(principal)
                elif source == "group":
                    org_groups[target].add(principal)
        elif kind == "group" and item.relation == "member":
            source, principal = _ref(item.user)
            if source == "user" and principal is not None:
                group_users[target].add(principal)

    criteria: list[ColumnElement[bool]] = []
    if rooms:
        criteria.append(Room.id.in_(rooms))
    if group_users:
        groups = await db.execute(select(Group.id, Group.org_id).where(Group.id.in_(group_users)))
        for gid, oid in groups:
            org_users[oid].update(group_users.pop(gid))
        if group_users:
            # A deleted group's origin is gone. Removing its stale userset can still end
            # a period whose organization boundary depended on this userset in OpenFGA.
            previously_open = select(RoomMemberPeriod.room_id).where(
                RoomMemberPeriod.user_id.in_(set.union(*group_users.values())),
                RoomMemberPeriod.ended_at.is_(None),
            )
            criteria.append(Room.id.in_(previously_open))

    org_ids = org_users.keys() | org_groups.keys()
    if org_ids:
        orgs = await db.execute(
            select(Organization.id, Organization.tenant_id).where(Organization.id.in_(org_ids))
        )
        for oid, tid in orgs:
            people = []
            if users := org_users.get(oid):
                people.append(candidate_user_rooms(tid, users))
            if gids := org_groups.get(oid):
                members = select(GroupMember.user_id).where(
                    GroupMember.org_id == oid,
                    GroupMember.tenant_id == tid,
                    GroupMember.group_id.in_(gids),
                )
                people.append(candidate_user_rooms(tid, members))
            criteria.append(and_(Room.org_id == oid, Room.tenant_id == tid, or_(*people)))
    if not criteria:
        return []
    stamp = now or datetime.now(UTC)
    # The same room may be reached through many successful tuples in one batch.
    # Take the row locks in the ordering used by the directory writers.
    affected = list(
        await db.scalars(
            select(Room.id)
            .where(Room.deleted_at.is_(None), or_(*criteria))
            .order_by(Room.id)
            .with_for_update()
        )
    )
    # A single group can span more rooms than one PostgreSQL statement can bind.
    for ids in batched(affected, 1000):
        await db.execute(
            update(Room)
            .where(
                Room.id.in_(ids),
                or_(Room.membership_check_at.is_(None), Room.membership_check_at > stamp),
            )
            .values(membership_check_at=stamp, updated_at=Room.updated_at)
            .execution_options(synchronize_session=False)
        )
    return affected
