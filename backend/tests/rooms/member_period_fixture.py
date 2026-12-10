"""OpenFGA test verdicts and Room membership confirmation fixtures."""

from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.authz.client import AuthzUnavailable, CheckQuery, Consistency, ListQuery
from app.authz.fake import FakeTupleStore
from app.authz.room_membership import room_member_paths, source_key
from app.authz.service import AuthzService
from app.database import platform_session
from app.models.room import Room, RoomMemberPeriod
from app.services.room_membership import confirm_room_members, reconcile_room_members
from tests.conftest import TestSession


async def seed_confirmed_membership(
    db: AsyncSession, user_id: UUID, *rooms: Room
) -> list[RoomMemberPeriod]:
    await db.flush()
    periods: list[RoomMemberPeriod] = []
    for room in rooms:
        if room.user_id == user_id:
            sources: dict[str, str | None] = {"owner": None}
        else:
            paths = room_member_paths(
                room.tenant_id, room.org_id, datetime.now(UTC), room_id=room.id
            ).subquery()
            actual = await db.execute(
                select(paths.c.source, paths.c.source_id, paths.c.expires_at).where(
                    paths.c.user_id == user_id
                )
            )
            sources = {
                source_key(source, source_id): deadline.replace(tzinfo=UTC).isoformat()
                if deadline
                else None
                for source, source_id, deadline in actual
            }
            assert sources, "Seed a real grant before declaring its view confirmed"
        periods.append(
            RoomMemberPeriod(
                tenant_id=room.tenant_id,
                org_id=room.org_id,
                room_id=room.id,
                user_id=user_id,
                confirmed_sources=sources,
            )
        )
    db.add_all(periods)
    await db.flush()
    return periods


@dataclass(slots=True)
class Projection(FakeTupleStore):
    visible: set[str] = field(default_factory=set)
    checks: list[CheckQuery] = field(default_factory=list)
    unavailable: bool = False

    def verdict(self, query: CheckQuery, consistency: Consistency) -> bool:
        assert consistency == "HIGHER_CONSISTENCY" and query.relation == "can_view"
        self.checks.append(query)
        if self.unavailable:
            raise AuthzUnavailable("check") from TimeoutError("permission check timed out")
        return query.user in self.visible

    async def check(
        self, query: CheckQuery, *, consistency: Consistency = "MINIMIZE_LATENCY"
    ) -> bool:
        return self.verdict(query, consistency)

    async def batch_check(
        self, queries: Sequence[CheckQuery], *, consistency: Consistency = "MINIMIZE_LATENCY"
    ) -> tuple[bool, ...]:
        return tuple(self.verdict(query, consistency) for query in queries)

    async def list_objects(self, query: ListQuery) -> tuple[str, ...]:
        raise AssertionError("A participant's current can_view requires a permission check")


async def source_changed(db: AsyncSession, room: Room, remote: Projection, when: datetime) -> None:
    calls = len(remote.checks)
    authz = AuthzService(remote, mode="enforce", clock=lambda: when)
    await reconcile_room_members(db, room, now=when, authz=authz)
    await db.commit()
    assert len(remote.checks) == calls


async def confirm(room: Room, remote: Projection, when: datetime) -> bool:
    async with platform_session("authz.outbox_drain", maker=TestSession) as worker:
        persisted = await worker.get(Room, room.id)
        assert persisted is not None
        authz = AuthzService(remote, mode="enforce", clock=lambda: when)
        complete = await confirm_room_members(worker, persisted, authz, now=when)
        await worker.commit()
        return complete


async def periods(room: Room, user_id: UUID) -> list[RoomMemberPeriod]:
    async with TestSession() as db:
        return list(
            await db.scalars(
                select(RoomMemberPeriod)
                .where(RoomMemberPeriod.room_id == room.id, RoomMemberPeriod.user_id == user_id)
                .order_by(RoomMemberPeriod.joined_at)
            )
        )
