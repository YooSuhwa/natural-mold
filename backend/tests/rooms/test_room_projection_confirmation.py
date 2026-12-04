"""R23 confirmation recovers in the projection worker without a user opening the room."""

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta
from uuid import UUID

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.authz import jobs
from app.authz.outbox import process_outbox
from app.authz.reconcile import reconcile_store
from app.authz.resource_lifecycle import on_resource_created
from app.authz.service import AuthzService
from app.models.room import Room, RoomMemberPeriod
from app.scheduler_job_ids import LeaderSchedulerJobId as JobId
from app.services.room_membership import reconcile_room_members
from app.services.tenants.versioning import utc_timestamp
from tests.authz.d04_support import OwnerStore, Unavailable, seed_scope
from tests.authz.test_authz_jobs import config
from tests.authz.unit_scope_fixture import TEST_ORG_ID, TEST_TENANT_ID
from tests.conftest import TEST_USER_ID, TestSession


async def _pending_room(db: AsyncSession, authz: AuthzService, at: datetime) -> Room:
    await seed_scope(db)
    room = Room(tenant_id=TEST_TENANT_ID, org_id=TEST_ORG_ID, user_id=TEST_USER_ID)
    db.add(room)
    await reconcile_room_members(db, room, authz=authz, now=at)
    return room


async def _joined(db: AsyncSession, room_id: UUID) -> list[datetime]:
    stamps = await db.scalars(
        select(RoomMemberPeriod.joined_at).where(
            RoomMemberPeriod.room_id == room_id, RoomMemberPeriod.user_id == TEST_USER_ID
        )
    )
    return [utc_timestamp(stamp) for stamp in stamps]


async def test_retried_tuple_writes_open_owner_period_at_confirmation_time(
    db: AsyncSession,
) -> None:
    start = datetime.now(UTC)
    recovered_at = start + timedelta(seconds=15)
    store = OwnerStore(fail_calls=2)
    authz = AuthzService(store, mode="enforce")
    room = await _pending_room(db, authz, start)
    change = await on_resource_created(db, room, mode="enforce", now=start)
    await db.commit()

    failed = await process_outbox(TestSession, store, authz=authz, now=start)
    assert failed.failed == change.outbox_ids and not store.stored()
    assert await _joined(db, room.id) == []

    recovered = await jobs.drain_outbox(TestSession, store, authz=authz, now=recovered_at)
    assert recovered.processed == change.outbox_ids
    assert await _joined(db, room.id) == [recovered_at]
    replay = await jobs.drain_outbox(TestSession, store, authz=authz, now=recovered_at)
    assert not replay.processed
    assert await _joined(db, room.id) == [recovered_at]


async def test_idle_scheduler_confirms_after_a_check_outage(
    db: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    start = datetime.now(UTC) - timedelta(minutes=1)
    unavailable = AuthzService(Unavailable(), mode="enforce")
    room = await _pending_room(db, unavailable, start)
    store = OwnerStore()
    change = await on_resource_created(db, room, mode="enforce", now=start)
    await db.commit()

    landed = await process_outbox(TestSession, store, authz=unavailable, now=start)
    assert landed.processed == change.outbox_ids
    assert await _joined(db, room.id) == []
    assert await db.scalar(select(Room.membership_check_at).where(Room.id == room.id)) is not None

    @asynccontextmanager
    async def opener() -> AsyncIterator[OwnerStore]:
        yield store

    monkeypatch.setattr("app.database.async_session", TestSession)
    monkeypatch.setattr(jobs, "runtime_authz", lambda: AuthzService(store, mode="enforce"))
    before = datetime.now(UTC)
    await jobs.run_job(JobId.AUTHZ_OUTBOX_DRAIN, config("enforce"), opener=opener)
    [joined_at] = await _joined(db, room.id)
    assert before <= joined_at <= datetime.now(UTC)
    assert await db.scalar(select(Room.membership_check_at).where(Room.id == room.id)) is None


async def test_reconcile_fill_reawakens_room_after_settled_denial(db: AsyncSession) -> None:
    start = datetime.now(UTC)
    repair_at = start + timedelta(minutes=1)
    store = OwnerStore()
    authz = AuthzService(store, mode="enforce")
    room = await _pending_room(db, authz, start)
    await db.commit()
    # The stored owner tuple is missing despite a durable SQL owner.
    await jobs.drain_outbox(TestSession, store, authz=authz, now=start)
    assert await _joined(db, room.id) == []
    assert await db.scalar(select(Room.membership_check_at).where(Room.id == room.id)) is None

    fill = await reconcile_store(TestSession, store, mode="fill", org_id=TEST_ORG_ID, now=repair_at)
    assert fill.queued >= 2
    applied = await jobs.drain_outbox(TestSession, store, authz=authz, now=repair_at)
    assert set(applied.processed) == set(fill.outbox_ids)
    assert await _joined(db, room.id) == [repair_at]
