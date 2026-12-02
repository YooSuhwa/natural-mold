"""Isolation, fairness and bounded parallelism for the Room membership confirmation worker."""

from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.authz import room_membership_drain as worker
from app.authz.client import AuthzUnavailable
from app.authz.fake import FakeAuthz
from app.authz.service import AuthzService
from app.authz.service_types import AuthzMode
from app.models.authz import ResourceGrant
from app.models.room import Room, RoomMemberPeriod
from app.services.tenants.versioning import utc_timestamp
from tests.authz.d04_support import OTHER_USER_ID, seed_scope
from tests.authz.unit_scope_fixture import TEST_ORG_ID, TEST_TENANT_ID
from tests.conftest import TEST_USER_ID
from tests.rooms.member_period_fixture import Projection
from tests.sqlite_test_engine import TestSession

NOW = datetime(2030, 1, 1, tzinfo=UTC)
MINUTE = timedelta(minutes=1)


async def test_worker_retries_failed_rooms_without_starving_later_due_work(
    db: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    await seed_scope(db)
    authz = AuthzService(FakeAuthz(), mode="enforce")
    order = ["oldest", "waiting", "ready", "next", "future", "clean"]
    schedule = [NOW - 3 * MINUTE, NOW - 2 * MINUTE, NOW - MINUTE, NOW, NOW + MINUTE, None]
    for name, due in zip(order, schedule, strict=True):
        db.add(
            Room(
                tenant_id=TEST_TENANT_ID,
                org_id=TEST_ORG_ID,
                user_id=TEST_USER_ID,
                name=name,
                membership_check_at=due,
            )
        )
    await db.commit()
    labels = dict((await db.execute(select(Room.id, Room.name))).tuples().all())
    seen: list[str] = []
    defer = True

    async def confirm(
        session: AsyncSession, room: Room, service: AuthzService, *, now: datetime | None = None
    ) -> bool:
        label = labels[room.id]
        assert service is authz and label is not None
        seen.append(label)
        if defer and label == "oldest":
            room.name = "uncommitted"
            await session.flush()
            raise AuthzUnavailable("batch_check")
        return not (defer and label == "waiting")

    monkeypatch.setattr(worker, "confirm_room_members", confirm)
    assert await worker.drain_room_memberships(TestSession, authz, now=NOW, limit=3) == 3
    assert seen == ["oldest", "waiting", "ready"]
    first = dict((await db.execute(select(Room.name, Room.membership_check_at))).tuples().all())
    for label in ("oldest", "waiting"):
        due = first[label]
        assert due is not None and utc_timestamp(due) > NOW
    assert first["ready"] is None and first["clean"] is None
    assert first["future"] is not None and utc_timestamp(first["future"]) == NOW + MINUTE
    assert first["next"] is not None and utc_timestamp(first["next"]) == NOW

    defer = False
    seen.clear()
    assert await worker.drain_room_memberships(TestSession, authz, now=NOW, limit=3) == 1
    assert seen == ["next"]
    seen.clear()
    retry_at = max(utc_timestamp(due) for due in first.values() if due is not None)
    await worker.drain_room_memberships(TestSession, authz, now=retry_at, limit=3)
    assert sorted(seen) == ["future", "oldest", "waiting"]
    assert all(due is None for due in await db.scalars(select(Room.membership_check_at)))


@pytest.mark.parametrize(
    ("mode", "types"),
    [("legacy", frozenset()), ("shadow", frozenset()), ("enforce", frozenset({"room"}))],
)
async def test_seeded_dirty_rooms_in_owner_only_modes_drain_without_remote_checks(
    db: AsyncSession, mode: AuthzMode, types: frozenset[str]
) -> None:
    await seed_scope(db)
    room = Room(
        tenant_id=TEST_TENANT_ID, org_id=TEST_ORG_ID, user_id=TEST_USER_ID, membership_check_at=NOW
    )
    db.add(room)
    await db.flush()
    db.add(
        ResourceGrant(
            tenant_id=room.tenant_id,
            org_id=room.org_id,
            resource_type="room",
            resource_id=room.id,
            relation="member",
            principal_type="user",
            principal_id=OTHER_USER_ID,
        )
    )
    await db.commit()
    remote = Projection(visible={f"user:{OTHER_USER_ID}"})
    service = AuthzService(remote, mode=mode, enforce_types=types)
    assert await worker.drain_room_memberships(TestSession, service, now=NOW) == 1
    assert await worker.drain_room_memberships(TestSession, service, now=NOW) == 0
    assert remote.checks == []
    assert list(await db.scalars(select(RoomMemberPeriod.user_id))) == [TEST_USER_ID]
