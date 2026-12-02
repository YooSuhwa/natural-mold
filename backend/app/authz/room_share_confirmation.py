"""Post-commit confirmation of the particular Room grant returned to a sharing client."""

from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Literal
from uuid import UUID

import anyio
from sqlalchemy import or_, select, update
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import load_only

from app.authz.denials import not_found
from app.authz.error_codes import authorization_error
from app.authz.outbox import Sessions
from app.authz.room_membership import (
    confirmed_periods,
    room_member_paths,
    source_confirmed,
    source_key,
)
from app.authz.room_owner_confirmation import current_room_owner, room_owner_witnessed
from app.authz.room_projection_pending import room_projection_pending
from app.authz.service_core import AuthzDecisions
from app.exceptions import AppError
from app.models.authz import ResourceGrant
from app.models.organization import Organization, Tenant
from app.models.organization_group import Group
from app.models.room import Room
from app.services.room_membership import confirm_room_members

ProjectionStatus = Literal["confirmed", "pending", "denied"]


class RoomShareDenied(AppError):
    def __init__(self) -> None:
        super().__init__("ROOM_GRANT_PROJECTION_DENIED", "룸 열람 권한을 확인할 수 없습니다", 409)


@dataclass(frozen=True, slots=True)
class _RoomTarget:
    tenant_id: UUID
    org_id: UUID
    room_id: UUID


@dataclass(frozen=True, slots=True)
class _Owner(_RoomTarget):
    user_id: UUID


@dataclass(frozen=True, slots=True)
class _Share(_RoomTarget):
    grant_id: UUID
    granted_at: datetime | None


def _utc(value: datetime) -> datetime:
    return value.replace(tzinfo=UTC) if value.tzinfo is None else value.astimezone(UTC)


async def _current_share(db: AsyncSession, share: _Share) -> tuple[Room, ResourceGrant]:
    row = (
        await db.execute(
            select(Room, ResourceGrant)
            .select_from(Room)
            .join(ResourceGrant, ResourceGrant.resource_id == Room.id)
            .join(Organization, Organization.id == Room.org_id)
            .join(Tenant, Tenant.id == Room.tenant_id)
            .where(
                Room.tenant_id == share.tenant_id,
                Room.org_id == share.org_id,
                Room.id == share.room_id,
                Room.deleted_at.is_(None),
                Organization.tenant_id == share.tenant_id,
                Organization.status == "active",
                Tenant.status == "active",
                ResourceGrant.id == share.grant_id,
                ResourceGrant.tenant_id == share.tenant_id,
                ResourceGrant.org_id == share.org_id,
                ResourceGrant.resource_type == "room",
                ResourceGrant.grant_kind == "share",
                ResourceGrant.state == "active",
                ResourceGrant.relation.in_(("manager", "editor", "member")),
                ResourceGrant.principal_type.in_(("user", "group")),
                ResourceGrant.condition_name.is_(None),
                or_(
                    ResourceGrant.principal_type == "user",
                    select(Group.id)
                    .where(
                        Group.id == ResourceGrant.principal_id,
                        Group.tenant_id == share.tenant_id,
                        Group.org_id == share.org_id,
                    )
                    .exists(),
                ),
            )
            .options(
                load_only(Room.id, Room.org_id, Room.tenant_id, Room.membership_check_at),
                load_only(
                    ResourceGrant.id,
                    ResourceGrant.principal_type,
                    ResourceGrant.granted_at,
                    ResourceGrant.expires_at,
                ),
            )
            .execution_options(populate_existing=True)
        )
    ).one_or_none()
    if row is None:
        raise not_found()
    room, grant = row
    if (
        grant.expires_at is not None
        and _utc(grant.expires_at) <= max(datetime.now(UTC), _utc(grant.granted_at))
    ) or (share.granted_at is not None and _utc(grant.granted_at) != _utc(share.granted_at)):
        raise not_found()
    return room, grant


async def _witnessed(db: AsyncSession, room: Room, grant: ResourceGrant) -> bool:
    stamp = datetime.now(UTC)
    kind = "direct" if grant.principal_type == "user" else "group"
    paths = room_member_paths(room.tenant_id, room.org_id, stamp, room_id=room.id).subquery()
    periods = confirmed_periods(room.tenant_id, room.org_id, room.id, stamp).subquery()
    rows = (
        await db.execute(
            select(paths.c.user_id, periods.c.confirmed_sources)
            .select_from(paths)
            .outerjoin(periods, periods.c.user_id == paths.c.user_id)
            .where(paths.c.source == kind, paths.c.source_id == grant.id)
        )
    ).all()
    if not rows:
        return kind == "group"
    required_end = _utc(grant.expires_at) if grant.expires_at is not None else None
    for _, evidence in rows:
        if evidence is None or not source_confirmed(evidence, kind, grant.id, stamp):
            return False
        recorded = evidence[source_key(kind, grant.id)]
        end = _utc(datetime.fromisoformat(recorded)) if recorded else None
        if end != required_end:
            return False
    return True


async def room_share_projection_status(
    db: AsyncSession,
    *,
    tenant_id: UUID,
    org_id: UUID,
    room_id: UUID,
    grant_id: UUID,
    granted_at: datetime,
) -> ProjectionStatus:
    """Read-only, under platform RLS after the caller has authorized this exact Room."""
    share = _Share(tenant_id, org_id, room_id, grant_id, granted_at)
    room, grant = await _current_share(db, share)
    if room.membership_check_at is not None or await room_projection_pending(db, room):
        return "pending"
    return "confirmed" if await _witnessed(db, room, grant) else "denied"


async def _set_due(db: AsyncSession, room: Room, *, pending: bool) -> None:
    change = update(Room).where(Room.id == room.id)
    if pending:
        # Leave a peer worker's existing retry/backoff in place.
        change = change.where(Room.membership_check_at.is_(None))
    await db.execute(
        change.values(
            membership_check_at=datetime.now(UTC) if pending else None, updated_at=Room.updated_at
        ).execution_options(synchronize_session=False)
    )


async def _current(db: AsyncSession, target: _Share | _Owner) -> tuple[Room, ResourceGrant | None]:
    if isinstance(target, _Share):
        return await _current_share(db, target)
    room = await current_room_owner(
        db,
        tenant_id=target.tenant_id,
        org_id=target.org_id,
        room_id=target.room_id,
        user_id=target.user_id,
    )
    return room, None


async def _proof(
    db: AsyncSession, target: _Share | _Owner, room: Room, grant: ResourceGrant | None
) -> bool:
    if isinstance(target, _Owner):
        return await room_owner_witnessed(db, room, target.user_id)
    if grant is None:
        raise not_found()
    return await _witnessed(db, room, grant)


async def _confirm(
    sessions: Sessions, authz: AuthzDecisions, target: _Share | _Owner, budget_seconds: float
) -> bool:
    shared = authz.enforces("room") and authz.enforces("agent")
    if not shared:
        if isinstance(target, _Share):
            raise RoomShareDenied()
        async with sessions() as db:
            await _current(db, target)
            return True  # The single-user rollout admits only this live SQL owner.
    deadline = anyio.current_time() + budget_seconds
    while True:
        async with sessions() as db:
            # A peer can own the outbox tuple or the Room itself. Never cancel an in-flight
            # DB operation or keep a Room lock while waiting for the peer to finish.
            claimed = await db.scalar(
                select(Room.id)
                .where(
                    Room.id == target.room_id,
                    Room.tenant_id == target.tenant_id,
                    Room.org_id == target.org_id,
                )
                .with_for_update(skip_locked=True)
            )
            room, grant = await _current(db, target)
            expires = _utc(grant.expires_at) if grant and grant.expires_at is not None else None
            if claimed is None:
                pending = room.membership_check_at is not None or await room_projection_pending(
                    db, room
                )
            else:
                queued = await room_projection_pending(db, room)
                if not queued:
                    if room.membership_check_at is None and await _proof(db, target, room, grant):
                        return True
                    if await confirm_room_members(db, room, authz, deadline=deadline):
                        room, grant = await _current(db, target)
                        witnessed = await _proof(db, target, room, grant)
                        await _set_due(db, room, pending=False)
                        await db.commit()
                        if witnessed:
                            return True
                        if isinstance(target, _Owner):
                            raise not_found()
                        raise RoomShareDenied()
                if room.membership_check_at is None:
                    await _set_due(db, room, pending=True)
                    await db.commit()
                pending = True
                if not queued:
                    return False  # A provider failure remains durably queued for the scheduler.
        # Leave enough time for another short claim. No cancellation reaches rollback/close.
        if deadline - anyio.current_time() <= 0.05:
            if expires is not None and expires <= datetime.now(UTC):
                raise not_found()
            if pending:
                return False
            raise authorization_error("authz_unavailable")
        await anyio.sleep(0.025)


async def confirm_room_share(
    sessions: Sessions,
    authz: AuthzDecisions,
    *,
    tenant_id: UUID,
    org_id: UUID,
    room_id: UUID,
    grant_id: UUID,
    granted_at: datetime | None = None,
    budget_seconds: float = 1.0,
) -> bool:
    """Wait for the exact Room grant persisted by the authorized sharing request."""
    return await _confirm(
        sessions, authz, _Share(tenant_id, org_id, room_id, grant_id, granted_at), budget_seconds
    )


async def confirm_room_owner(
    sessions: Sessions,
    authz: AuthzDecisions,
    *,
    tenant_id: UUID,
    org_id: UUID,
    room_id: UUID,
    user_id: UUID,
    budget_seconds: float = 1.0,
) -> bool:
    """Creation and idempotent replay confirm this owner's own current period."""
    return await _confirm(
        sessions, authz, _Owner(tenant_id, org_id, room_id, user_id), budget_seconds
    )
