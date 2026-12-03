"""Scoped SQL source for Room membership, role bounds, roster and continuous periods."""

from datetime import UTC, datetime
from typing import Final
from uuid import UUID

from sqlalchemy import ColumnElement, DateTime, Select, and_, cast, func, literal, null, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.authz.grant_validation import ROOM_GRANT_LEVELS
from app.authz.org_context import OrgContext
from app.models.authz import ResourceGrant
from app.models.organization import Organization, OrganizationMember, Tenant, TenantMember
from app.models.organization_group import Group, GroupMember
from app.models.room import Room, RoomMemberPeriod
from app.models.user import User
from app.schemas.room import RoomMemberRole as RoomRole

ROOM_ROLE_ORDER: Final[tuple[RoomRole, ...]] = ("owner", "manager", "editor", "member")


def room_member_paths(
    tenant_id: UUID | ColumnElement[UUID],
    org_id: UUID | ColumnElement[UUID],
    now: datetime | ColumnElement[datetime],
    *,
    room_id: UUID | ColumnElement[UUID] | None = None,
    include_shared: bool = True,
) -> Select[tuple[UUID, UUID, str, str, str, datetime | None, UUID]]:
    """Each row is one live source. An org/tenant admin role alone yields no participant."""
    rooms = select(Room.id, Room.user_id).where(
        Room.tenant_id == tenant_id, Room.org_id == org_id, Room.deleted_at.is_(None)
    )
    if room_id is not None:
        rooms = rooms.where(Room.id == room_id)
    scoped = rooms.cte()
    owner = select(
        scoped.c.id.label("room_id"),
        scoped.c.user_id,
        literal("owner").label("role"),
        literal("owner").label("source"),
        cast(null(), DateTime(timezone=True)).label("expires_at"),
        scoped.c.user_id.label("source_id"),
    )
    if include_shared:
        grant = ResourceGrant
        grants = (
            select(
                grant.id,
                grant.resource_id,
                grant.principal_id,
                grant.principal_type,
                grant.relation,
                grant.expires_at,
            )
            .join(scoped, scoped.c.id == grant.resource_id)
            .where(
                grant.resource_type == "room",
                grant.org_id == org_id,
                grant.tenant_id == tenant_id,
                grant.grant_kind == "share",
                grant.relation.in_(ROOM_GRANT_LEVELS),
                grant.state == "active",
                grant.condition_name.is_(None),
                or_(
                    grant.expires_at.is_(None),
                    and_(grant.expires_at > now, grant.expires_at > grant.granted_at),
                ),
            )
            .cte()
        )
        direct = select(
            grants.c.resource_id,
            grants.c.principal_id,
            grants.c.relation,
            literal("direct"),
            grants.c.expires_at,
            grants.c.id,
        ).where(grants.c.principal_type == "user")
        groups = (
            select(
                grants.c.resource_id,
                GroupMember.user_id,
                grants.c.relation,
                literal("group"),
                grants.c.expires_at,
                grants.c.id,
            )
            .select_from(grants)
            .join(Group, Group.id == grants.c.principal_id)
            .join(GroupMember, GroupMember.group_id == Group.id)
            .where(
                grants.c.principal_type == "group",
                Group.org_id == org_id,
                Group.tenant_id == tenant_id,
                GroupMember.org_id == org_id,
                GroupMember.tenant_id == tenant_id,
            )
        )
        paths = owner.union_all(direct, groups).subquery()
    else:
        paths = owner.subquery()
    return (
        select(
            paths.c.room_id,
            User.id.label("user_id"),
            func.coalesce(func.nullif(User.display_name, ""), User.name),
            paths.c.role,
            paths.c.source,
            paths.c.expires_at,
            paths.c.source_id,
        )
        .select_from(paths)
        .join(User, User.id == paths.c.user_id)
        .join(OrganizationMember, OrganizationMember.user_id == User.id)
        .join(TenantMember, TenantMember.user_id == User.id)
        .join(Organization, Organization.id == OrganizationMember.org_id)
        .join(Tenant, Tenant.id == Organization.tenant_id)
        .where(
            User.is_active.is_(True),
            OrganizationMember.org_id == org_id,
            OrganizationMember.tenant_id == tenant_id,
            OrganizationMember.status == "active",
            TenantMember.tenant_id == tenant_id,
            TenantMember.status == "active",
            Organization.status == "active",
            Tenant.id == tenant_id,
            Tenant.status == "active",
        )
    )


def room_member_predicate(
    context: OrgContext, *, now: datetime | None = None
) -> ColumnElement[bool]:
    """Current source candidates for the separate OpenFGA decision on a room."""
    paths = room_member_paths(
        context.tenant_id, context.org_id, now or datetime.now(UTC)
    ).subquery()
    return Room.id.in_(select(paths.c.room_id).where(paths.c.user_id == context.user_id))


def source_key(source: str, grant_id: UUID) -> str:
    return "owner" if source == "owner" else f"{source}:{grant_id}"


def source_confirmed(
    confirmed: dict[str, str | None], source: str, grant_id: UUID, stamp: datetime
) -> bool:
    key = source_key(source, grant_id)
    if key not in confirmed:
        return False
    end = confirmed[key]
    return end is None or datetime.fromisoformat(end) > stamp


def active_room_periods(
    tenant_id: UUID | ColumnElement[UUID],
    org_id: UUID | ColumnElement[UUID],
    room_id: UUID | ColumnElement[UUID],
    stamp: datetime | ColumnElement[datetime],
) -> Select[tuple[UUID, UUID, dict[str, str | None] | None]]:
    period = RoomMemberPeriod
    return select(period.id, period.user_id, period.confirmed_sources).where(
        period.tenant_id == tenant_id,
        period.org_id == org_id,
        period.room_id == room_id,
        period.ended_at.is_(None),
        period.joined_at <= stamp,
        or_(period.valid_until.is_(None), period.valid_until > stamp),
    )


def confirmed_periods(
    tenant_id: UUID, org_id: UUID, room_id: UUID, stamp: datetime
) -> Select[tuple[UUID, dict[str, str | None] | None]]:
    period = RoomMemberPeriod
    return (
        active_room_periods(tenant_id, org_id, room_id, stamp)
        .with_only_columns(period.user_id, period.confirmed_sources)
        .where(period.confirmed_sources.is_not(None))
    )


def confirmed_room_member_predicate(
    context: OrgContext, *, now: datetime | None = None
) -> ColumnElement[bool]:
    stamp = now or datetime.now(UTC)
    period = RoomMemberPeriod
    return (
        select(period.id)
        .where(
            period.room_id == Room.id,
            period.tenant_id == context.tenant_id,
            period.org_id == context.org_id,
            period.user_id == context.user_id,
            period.ended_at.is_(None),
            period.confirmed_sources.is_not(None),
            period.joined_at <= stamp,
            or_(period.valid_until.is_(None), period.valid_until > stamp),
        )
        .exists()
    )


async def effective_room_role(
    db: AsyncSession,
    context: OrgContext,
    room_id: UUID,
    *,
    now: datetime | None = None,
    confirmed_only: bool = False,
) -> RoomRole | None:
    """The actor's highest live room role, including changes awaiting FGA projection."""
    stamp = now or datetime.now(UTC)
    paths = room_member_paths(context.tenant_id, context.org_id, stamp, room_id=room_id).subquery()
    if confirmed_only:
        periods = confirmed_periods(context.tenant_id, context.org_id, room_id, stamp).subquery()
        query = (
            select(paths.c.role, paths.c.source, paths.c.source_id, periods.c.confirmed_sources)
            .join_from(paths, periods, periods.c.user_id == paths.c.user_id)
            .where(paths.c.user_id == context.user_id)
        )
        roles = {
            role
            for role, source, source_id, confirmed in await db.execute(query)
            if source_confirmed(confirmed, source, source_id, stamp)
        }
    else:
        roles = set(
            await db.scalars(select(paths.c.role).where(paths.c.user_id == context.user_id))
        )
    return next((role for role in ROOM_ROLE_ORDER if role in roles), None)
