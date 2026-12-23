"""Concurrent membership workers claim disjoint rooms under a non-owner PostgreSQL role."""

import asyncio
from datetime import UTC, datetime, timedelta
from uuid import UUID, uuid4

import pytest
from sqlalchemy import insert, select, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from app.authz import room_membership_drain as worker
from app.authz.fake import FakeAuthz
from app.authz.service import AuthzService
from app.config import settings
from app.database import platform_sessions, tenant_sessions
from app.models.room import Room
from tests.authz.head_template_database import off_the_loop
from tests.authz.i06_rls_lab import async_url, rls_lab
from tests.authz.test_ag_ui_command_receipt_integration import actor

NOW = datetime(2030, 1, 1, tzinfo=UTC)
MINUTE = timedelta(minutes=1)


async def test_two_drains_skip_locked_rooms_and_respect_the_session_tenant(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(settings, "db_rls_enabled", True)
    authz = AuthzService(FakeAuthz(), mode="enforce")
    first, second, idle = uuid4(), uuid4(), uuid4()
    entered, release = asyncio.Event(), asyncio.Event()
    confirmed: list[UUID] = []

    async def confirm(
        _db: AsyncSession, room: Room, _service: AuthzService, *, now: datetime | None = None
    ) -> bool:
        confirmed.append(room.id)
        if room.id == first:
            entered.set()
            await release.wait()
        return True

    monkeypatch.setattr(worker, "confirm_room_members", confirm)
    async with off_the_loop(rls_lab()) as lab:
        owner = actor(lab, lab.tenant_a).context
        foreign = actor(lab, lab.tenant_b).context
        with lab.admin.begin() as admin:
            for room_id, due, ctx in (
                (first, NOW - MINUTE, owner),
                (second, NOW, owner),
                (idle, None, foreign),
            ):
                admin.execute(
                    insert(Room).values(
                        id=room_id,
                        user_id=ctx.user_id,
                        org_id=ctx.org_id,
                        tenant_id=ctx.tenant_id,
                        membership_check_at=due,
                    )
                )
        engine = create_async_engine(async_url(lab.app_url))
        maker = async_sessionmaker(engine)
        sessions = platform_sessions("authz.outbox_drain", maker=maker)
        try:
            async with asyncio.timeout(15), asyncio.TaskGroup() as tasks:
                tasks.create_task(worker.drain_room_memberships(sessions, authz, now=NOW, limit=1))
                await entered.wait()
                await worker.drain_room_memberships(sessions, authz, now=NOW, limit=1)
                assert confirmed == [first, second]
                with lab.admin.connect() as admin:
                    visible = dict(
                        admin.execute(select(Room.id, Room.membership_check_at)).tuples().all()
                    )
                    assert visible[first] is not None and visible[second] is None
                release.set()
            with lab.admin.begin() as admin:
                assert list(admin.scalars(select(Room.membership_check_at))) == [None] * 3
                admin.execute(update(Room).where(Room.id == idle).values(membership_check_at=NOW))
            assert (
                await worker.drain_room_memberships(
                    tenant_sessions(owner, maker=maker), authz, now=NOW
                )
                == 0
            )
            assert confirmed == [first, second]
        finally:
            await engine.dispose()
