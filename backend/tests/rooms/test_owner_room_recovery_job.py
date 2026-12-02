"""Recover migrated rooms on the local authority before enabling shared room access."""

from datetime import UTC, datetime, timedelta
from unittest.mock import AsyncMock

import pytest
from apscheduler.jobstores.memory import MemoryJobStore
from apscheduler.schedulers.asyncio import AsyncIOScheduler
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app import scheduler, scheduler_runtime
from app.authz import runtime
from app.authz.runtime import UnconsultedClient
from app.authz.service import AuthzMode, AuthzService
from app.models.room import Room, RoomMemberPeriod
from app.scheduler_job_ids import LeaderSchedulerJobId
from tests.authz.d04_support import seed_scope
from tests.authz.unit_scope_fixture import TEST_ORG_ID, TEST_TENANT_ID
from tests.conftest import TEST_USER_ID, TestSession


@pytest.mark.parametrize(
    ("mode", "types"),
    [
        ("legacy", frozenset()),
        ("shadow", frozenset()),
        ("enforce", frozenset({"room"})),
        ("enforce", frozenset({"agent"})),
    ],
)
async def test_fenced_owner_job_recovers_dirty_room_without_openfga(
    db: AsyncSession, monkeypatch: pytest.MonkeyPatch, mode: AuthzMode, types: frozenset[str]
) -> None:
    await seed_scope(db)
    room = Room(
        org_id=TEST_ORG_ID,
        tenant_id=TEST_TENANT_ID,
        user_id=TEST_USER_ID,
        membership_check_at=datetime.now(UTC) - timedelta(minutes=1),
    )
    db.add(room)
    await db.commit()
    authz = AuthzService(UnconsultedClient(), mode=mode, enforce_types=types)
    monkeypatch.setattr(runtime, "runtime_authz", lambda: authz)
    monkeypatch.setattr("app.database.async_session", TestSession)
    monkeypatch.setattr(
        scheduler_runtime, "scheduler_leader_is_healthy", AsyncMock(side_effect=[False, True])
    )
    store = AsyncIOScheduler(jobstores={"default": MemoryJobStore()})
    store.start(paused=True)
    monkeypatch.setattr(scheduler, "get_scheduler", lambda: store)
    job_id = LeaderSchedulerJobId.ROOM_MEMBERSHIP_RECOVERY
    try:
        scheduler.register_room_membership_recovery_job()
        job = store.get_job(job_id)
        assert job is not None and job.func is scheduler_runtime.run_leader_scheduler_job
        assert job.coalesce and job.max_instances == 1
        periods = select(RoomMemberPeriod.user_id).where(RoomMemberPeriod.room_id == room.id)
        await job.func(*job.args)
        assert list(await db.scalars(periods)) == []
        await job.func(*job.args)
        assert list(await db.scalars(periods)) == [TEST_USER_ID]
        await db.refresh(room)
        assert room.membership_check_at is None
        # The projection outbox takes over when both permissions are enforced.
        authz = AuthzService(UnconsultedClient(), mode="enforce")
        scheduler.register_room_membership_recovery_job()
        assert store.get_job(job_id) is None
    finally:
        store.shutdown(wait=False)
