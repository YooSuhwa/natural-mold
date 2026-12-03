"""Effective Room roster and continuous periods of access (R23)."""

from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Final
from uuid import UUID

from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm.attributes import set_committed_value

from app.authz.client import AuthzUnavailable
from app.authz.principal import Principal
from app.authz.room_membership import (
    ROOM_ROLE_ORDER,
    RoomRole,
    active_room_periods,
    room_member_paths,
    source_confirmed,
    source_key,
)
from app.authz.room_projection_pending import room_projection_pending
from app.authz.service_core import AuthzDecisions
from app.models.room import Room, RoomMemberPeriod
from app.schemas.room import RoomMemberSource

_SOURCES: Final[tuple[RoomMemberSource, ...]] = ("owner", "direct", "group")
type Sources = dict[str, datetime | None]
type Coverage = dict[UUID, Sources]


@dataclass(frozen=True, slots=True)
class RoomPerson:
    user_id: UUID
    display_name: str
    role: RoomRole
    sources: tuple[RoomMemberSource, ...]
    period_id: UUID | None


def _utc(value: datetime) -> datetime:
    return value.replace(tzinfo=UTC) if value.tzinfo is None else value.astimezone(UTC)


def _stamp(now: datetime | None) -> datetime:
    return _utc(now) if now is not None else datetime.now(UTC)


def _last_deadline(sources: Sources) -> datetime | None:
    finite = [deadline for deadline in sources.values() if deadline is not None]
    return max(finite) if len(finite) == len(sources) else None


def _shared(authz: AuthzDecisions) -> bool:
    return authz.enforces("room") and authz.enforces("agent")


async def room_people(
    db: AsyncSession, room: Room, *, include_shared: bool, now: datetime | None = None
) -> list[RoomPerson]:
    stamp = _stamp(now)
    paths = room_member_paths(
        room.tenant_id, room.org_id, stamp, room_id=room.id, include_shared=include_shared
    ).subquery()
    periods = active_room_periods(room.tenant_id, room.org_id, room.id, stamp).subquery()
    query = select(paths, periods.c.id, periods.c.confirmed_sources).join_from(
        paths, periods, periods.c.user_id == paths.c.user_id, isouter=not include_shared
    )
    people: dict[UUID, tuple[str, set[str], set[str], UUID | None]] = {}
    for row in await db.execute(query):
        _, user_id, display_name, role, source, _, source_id, period_id, confirmed = row
        if include_shared and not source_confirmed(confirmed or {}, source, source_id, stamp):
            continue
        _, roles, sources, _ = people.setdefault(user_id, (display_name, set(), set(), period_id))
        roles.add(role)
        sources.add(source)
    roster = [
        RoomPerson(
            user_id,
            display_name,
            next(role for role in ROOM_ROLE_ORDER if role in roles),
            tuple(source for source in _SOURCES if source in sources),
            period_id,
        )
        for user_id, (display_name, roles, sources, period_id) in people.items()
    ]
    return sorted(
        roster, key=lambda p: (ROOM_ROLE_ORDER.index(p.role), p.display_name.casefold(), p.user_id)
    )


async def _coverage(db: AsyncSession, room: Room, stamp: datetime, *, shared: bool) -> Coverage:
    paths = room_member_paths(
        room.tenant_id, room.org_id, stamp, room_id=room.id, include_shared=shared
    ).subquery()
    rows = await db.execute(
        select(paths.c.user_id, paths.c.source, paths.c.source_id, paths.c.expires_at)
    )
    coverage: Coverage = {}
    for user_id, source, source_id, expiry in rows:
        sources = coverage.setdefault(user_id, {})
        sources[source_key(source, source_id)] = _utc(expiry) if expiry is not None else None
    return coverage


def _continuous(confirmed: dict[str, str | None], current: Sources, stamp: datetime) -> Sources:
    """Only a previously acknowledged path can bridge two source changes."""
    paths: Sources = {}
    for key in confirmed.keys() & current.keys():
        recorded = confirmed[key]
        previous = datetime.fromisoformat(recorded) if recorded is not None else None
        limits = [end for end in (current[key], previous) if end is not None]
        deadline = min(limits) if limits else None
        if deadline is None or deadline > stamp:
            paths[key] = deadline
    return paths


def _encode(sources: Sources) -> dict[str, str | None]:
    return {
        key: deadline.isoformat() if deadline is not None else None
        for key, deadline in sources.items()
    }


async def _settle(
    db: AsyncSession,
    room: Room,
    coverage: Coverage,
    stamp: datetime,
    *,
    shared: bool,
    open_verified: bool,
    joined_seq: int,
) -> None:
    existing = await db.scalars(
        select(RoomMemberPeriod)
        .where(
            RoomMemberPeriod.room_id == room.id,
            RoomMemberPeriod.tenant_id == room.tenant_id,
            RoomMemberPeriod.org_id == room.org_id,
            RoomMemberPeriod.ended_at.is_(None),
        )
        .execution_options(populate_existing=True)
    )
    for period in existing:
        old_end = _utc(period.valid_until) if period.valid_until is not None else None
        if old_end is not None and old_end <= stamp:
            period.ended_at = old_end
            continue
        current = coverage.get(period.user_id, {})
        surviving = (
            _continuous(period.confirmed_sources or {}, current, stamp) if shared else current
        )
        if not surviving:
            period.ended_at = max(_utc(period.joined_at), stamp)
            continue
        retained = current if open_verified else surviving
        period.valid_until = _last_deadline(retained)
        period.confirmed_sources = _encode(retained) if shared else None
        del coverage[period.user_id]
    # Close the partial unique slot before inserting a rejoin.
    await db.flush()
    if open_verified:
        db.add_all(
            RoomMemberPeriod(
                room_id=room.id,
                tenant_id=room.tenant_id,
                org_id=room.org_id,
                user_id=user_id,
                joined_at=stamp,
                joined_seq=joined_seq,
                valid_until=_last_deadline(sources),
                confirmed_sources=_encode(sources) if shared else None,
            )
            for user_id, sources in coverage.items()
        )
        await db.flush()


async def _lock_room(db: AsyncSession, room: Room) -> int:
    await db.flush()
    result = await db.execute(
        select(Room.journal_seq)
        .where(Room.id == room.id, Room.tenant_id == room.tenant_id, Room.org_id == room.org_id)
        .with_for_update()
    )
    return result.scalar_one()


async def reconcile_room_members(
    db: AsyncSession,
    room: Room,
    *,
    now: datetime | None = None,
    authz: AuthzDecisions | None = None,
) -> None:
    """Close lost access in the source transaction and queue multiplayer confirmation."""
    if authz is None:
        from app.authz.conversation_agent_checks import current_authz

        authz = current_authz()
    joined_seq = await _lock_room(db, room)
    stamp = _stamp(now)
    shared = _shared(authz)
    coverage = await _coverage(db, room, stamp, shared=shared)
    due = stamp if shared and coverage else None
    await _settle(
        db, room, coverage, stamp, shared=shared, open_verified=not shared, joined_seq=joined_seq
    )
    # Bookkeeping must not reorder or update the user-visible room.
    await db.execute(
        update(Room)
        .where(Room.id == room.id, Room.tenant_id == room.tenant_id, Room.org_id == room.org_id)
        .values(membership_check_at=due, updated_at=Room.updated_at)
        .execution_options(synchronize_session=False)
    )
    set_committed_value(room, "membership_check_at", due)


async def confirm_room_members(
    db: AsyncSession,
    room: Room,
    authz: AuthzDecisions,
    *,
    now: datetime | None = None,
    deadline: float | None = None,
) -> bool:
    """Settle a dirty room after projection. False leaves it durably queued for retry."""
    joined_seq = await _lock_room(db, room)
    stamp = _stamp(now)
    shared = _shared(authz)
    coverage = await _coverage(db, room, stamp, shared=shared)
    if shared and coverage:
        if await room_projection_pending(db, room, now=stamp):
            return False
        principals = [
            Principal(kind="user", id=user_id, org_id=room.org_id) for user_id in coverage
        ]
        try:
            viewed = await authz.permitted_principals(
                principals,
                "can_view",
                f"room:{room.id}",
                consistency="HIGHER_CONSISTENCY",
                deadline=deadline,
            )
        except AuthzUnavailable:
            return False
        # Recheck deadlines against the instant at which the external check finished.
        stamp = _stamp(now)
        eligible: Coverage = {}
        for person in viewed:
            valid = {
                key: end for key, end in coverage[person.id].items() if end is None or end > stamp
            }
            if valid:
                eligible[person.id] = valid
        coverage = eligible
    await _settle(
        db, room, coverage, stamp, shared=shared, open_verified=True, joined_seq=joined_seq
    )
    return True
