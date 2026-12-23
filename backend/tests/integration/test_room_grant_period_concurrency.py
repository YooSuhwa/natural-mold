"""R23 membership transitions under the real room-grant transaction locks."""

import asyncio
from collections.abc import AsyncIterator, Iterator
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta
from uuid import UUID

import pytest
from sqlalchemy import func, select, text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from app.authz import room_share_confirmation
from app.authz.client import CheckQuery
from app.authz.conversation_agent_checks import bind_request_authz
from app.authz.grants import GrantRequest, GrantService, GrantTarget
from app.authz.outbox import Sessions, process_outbox
from app.authz.resource_lifecycle import on_resource_created
from app.authz.revocations import current_epoch
from app.authz.room_membership import effective_room_role
from app.authz.room_share_confirmation import confirm_room_share
from app.authz.service import AuthzService
from app.config import settings
from app.database import platform_session, platform_sessions, tenant_session
from app.feature_settings import PROJECTS_ROOMS, with_feature
from app.models.authz import AuthzOutbox, AuthzRevocation, ResourceGrant
from app.models.organization import Tenant
from app.models.organization_group import Group, GroupMember
from app.models.room import Room, RoomMemberPeriod
from app.services import room_membership
from app.services.room_membership import confirm_room_members
from tests.authz.d04_support import OTHER_USER_ID, OwnerStore, Unavailable, seed_scope
from tests.authz.grant_testkit import Clock
from tests.authz.i06_rls_lab import RlsLab, async_url, rls_lab
from tests.authz.unit_scope_fixture import unit_context
from tests.conftest import TEST_USER_ID
from tests.integration.recovery_timing import RecoveryTiming
from tests.rooms.member_period_fixture import Projection
from tests.rooms.member_room_http import get_member_room

OWNER = unit_context(TEST_USER_ID)
START = datetime(2030, 1, 1, tzinfo=UTC)
MINUTE = timedelta(minutes=1)


@pytest.fixture(scope="module")
def lab() -> Iterator[RlsLab]:
    with rls_lab() as database:
        yield database


@pytest.fixture
async def sessions(
    lab: RlsLab, monkeypatch: pytest.MonkeyPatch
) -> AsyncIterator[async_sessionmaker[AsyncSession]]:
    monkeypatch.setattr(settings, "db_rls_enabled", True)
    admin = create_async_engine(async_url(lab.admin_url))
    try:
        async with AsyncSession(admin) as db:
            await seed_scope(db)
    finally:
        await admin.dispose()
    app = create_async_engine(async_url(lab.app_url))
    try:
        yield async_sessionmaker(app, expire_on_commit=False)
    finally:
        await app.dispose()


async def create_room(db: AsyncSession) -> GrantTarget:
    room = Room(user_id=OWNER.user_id, tenant_id=OWNER.tenant_id, org_id=OWNER.org_id)
    db.add(room)
    await db.flush()
    return GrantTarget("room", room.id)


async def room_services(
    sessions: async_sessionmaker[AsyncSession],
) -> tuple[GrantService, AuthzService, Clock]:
    clock = Clock()
    clock.now = START
    projection = Projection(visible={f"user:{OWNER.user_id}", f"user:{OTHER_USER_ID}"})
    authz = await bind_request_authz(AuthzService(projection, mode="enforce", clock=clock))
    grants = GrantService(
        projection, platform_sessions("authz.outbox_apply", maker=sessions), clock=clock
    )
    return grants, authz, clock


async def confirm(
    sessions: async_sessionmaker[AsyncSession],
    target: GrantTarget,
    authz: AuthzService,
    now: datetime,
) -> bool:
    async with platform_session("authz.outbox_drain", maker=sessions) as db:
        room = await db.get(Room, target.resource_id)
        assert room is not None
        settled = await confirm_room_members(db, room, authz, now=now)
        await db.commit()
        return settled


async def commit_after_lock_wait[T](
    holder: AsyncSession, waiter_pid: int, competing: asyncio.Task[T]
) -> T:
    """Release the first writer only once PostgreSQL confirms it blocks this exact waiter."""
    try:
        async with asyncio.timeout(10):
            while not await holder.scalar(
                text("SELECT pg_backend_pid() = ANY(pg_blocking_pids(:waiter))"),
                {"waiter": waiter_pid},
            ):
                if competing.done():
                    await competing
                    pytest.fail("Second writer finished while the first still held the lock")
                await asyncio.sleep(0.01)
            await holder.commit()
            return await competing
    finally:
        if not competing.done():
            competing.cancel()
            await asyncio.gather(competing, return_exceptions=True)


async def revocation_state(db: AsyncSession) -> tuple[int, int]:
    markers = await db.scalar(select(func.count()).select_from(AuthzRevocation))
    assert markers is not None
    return await current_epoch(db, OWNER.org_id), markers


async def member_periods(db: AsyncSession, room_id: UUID) -> list[RoomMemberPeriod]:
    return list(
        await db.scalars(
            select(RoomMemberPeriod)
            .where(RoomMemberPeriod.room_id == room_id, RoomMemberPeriod.user_id == OTHER_USER_ID)
            .order_by(RoomMemberPeriod.joined_at)
        )
    )


class MemberStore(OwnerStore):
    """Derive room member reads from the tuples the outbox writer actually applied."""

    def _allowed(self, query: CheckQuery) -> bool:
        if query.relation == "can_view" and (query.user, "member", query.object) in self.tuples:
            return (f"organization:{OWNER.org_id}", "org", query.object) in self.tuples
        return super()._allowed(query)


@pytest.mark.parametrize(
    "condition", ["ready", "outbox-busy", "room-busy", "room-released", "fga-down"]
)
async def test_room_share_confirmation_bounds_lock_wait_and_opens_the_first_member_get(
    sessions: async_sessionmaker[AsyncSession], condition: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    store = MemberStore()
    authz = await bind_request_authz(AuthzService(store, mode="enforce"))
    workers = platform_sessions("authz.outbox_drain", maker=sessions)
    async with tenant_session(OWNER, maker=sessions) as db:
        company = await db.get(Tenant, OWNER.tenant_id)
        assert company is not None
        company.settings = with_feature(company.settings, PROJECTS_ROOMS, True)
        room = Room(user_id=OWNER.user_id, tenant_id=OWNER.tenant_id, org_id=OWNER.org_id)
        db.add(room)
        created = await on_resource_created(db, room, mode="enforce")
        await db.commit()
        target = GrantTarget("room", room.id)
    assert (
        await process_outbox(workers, store, ids=created.outbox_ids)
    ).processed == created.outbox_ids

    async with tenant_session(OWNER, maker=sessions) as db:
        share = await GrantService(authz=authz).grant(
            db, OWNER, target, GrantRequest("member", "user", OTHER_USER_ID)
        )
        await db.commit()
    grant_id = share.grant.id

    async def confirm_share(
        budget: float, decisions: AuthzService = authz, pool: Sessions = workers
    ) -> bool:
        return await confirm_room_share(
            pool,
            decisions,
            tenant_id=OWNER.tenant_id,
            org_id=OWNER.org_id,
            room_id=target.resource_id,
            grant_id=grant_id,
            granted_at=share.grant.granted_at,
            budget_seconds=budget,
        )

    if condition != "outbox-busy":
        assert (
            await process_outbox(workers, store, ids=share.outbox_ids)
        ).processed == share.outbox_ids
    if condition in {"outbox-busy", "room-busy", "fga-down"}:
        async with workers() as holder:
            if condition == "outbox-busy":
                (pending_id,) = share.outbox_ids
                locked = select(AuthzOutbox.id).where(AuthzOutbox.id == pending_id)
                assert await holder.scalar(locked.with_for_update()) is not None
                own_attempt = await process_outbox(workers, store, ids=share.outbox_ids)
                assert own_attempt.processed == ()
            elif condition == "room-busy":
                lock_room = select(Room.id).where(Room.id == target.resource_id)
                assert await holder.scalar(lock_room.with_for_update()) is not None
            await holder.connection()
            async with workers() as ready:
                assert await ready.scalar(text("select 1")) == 1

            unavailable = Unavailable()
            checker = (
                AuthzService(unavailable, mode="enforce") if condition == "fga-down" else authz
            )
            with monkeypatch.context() as patch, RecoveryTiming() as timing:
                patch.setattr(
                    room_share_confirmation,
                    "_current",
                    timing.observe("lock_attempt", room_share_confirmation._current),
                )
                patch.setattr(
                    room_membership,
                    "_coverage",
                    timing.observe("members", room_membership._coverage),
                )
                patch.setattr(
                    unavailable,
                    "batch_check",
                    timing.observe("unavailable", unavailable.batch_check),
                )

                @asynccontextmanager
                async def timed_sessions() -> AsyncIterator[AsyncSession]:
                    async with workers() as session:
                        await session.connection()
                        timing.mark("connected")
                        yield session

                async with asyncio.timeout(30):
                    assert not await confirm_share(0.1, checker, timed_sessions)
                if condition == "fga-down":
                    assert "unavailable" in timing.points
            assert await member_periods(holder, target.resource_id) == []
            due = await holder.scalar(
                select(Room.membership_check_at).where(Room.id == target.resource_id)
            )
            assert due is not None
            await holder.commit()
        if condition == "outbox-busy":
            assert (
                await process_outbox(workers, store, ids=share.outbox_ids)
            ).processed == share.outbox_ids
    if condition == "room-released":
        first_attempt = asyncio.Event()

        @asynccontextmanager
        async def observed_sessions() -> AsyncIterator[AsyncSession]:
            async with workers() as db:
                yield db
            first_attempt.set()

        async with workers() as peer:
            lock_room = select(Room.id).where(Room.id == target.resource_id).with_for_update()
            assert await peer.scalar(lock_room) is not None
            async with asyncio.TaskGroup() as tasks:
                pending = tasks.create_task(confirm_share(30, pool=observed_sessions))
                await asyncio.wait_for(first_attempt.wait(), timeout=30)
                assert not pending.done()
                await peer.commit()
            assert pending.result()
    else:
        assert await confirm_share(30)
    first = await get_member_room(sessions, authz, target.resource_id)
    assert first.status_code == 200, first.text
    assert first.json()["id"] == str(target.resource_id)
    assert "can_view" in first.json()["permissions"]


async def test_expiry_waits_for_room_renewal_and_commits_no_revocation(
    sessions: async_sessionmaker[AsyncSession],
    lab: RlsLab,
) -> None:
    old_deadline = START + MINUTE
    renewed_at, new_deadline = START + 2 * MINUTE, START + 5 * MINUTE
    service, authz, clock = await room_services(sessions)
    async with tenant_session(OWNER, maker=sessions) as db:
        target = await create_room(db)
        first = await service.grant(
            db,
            OWNER,
            target,
            GrantRequest("member", "user", OTHER_USER_ID, expires_at=old_deadline),
        )
        grant_id = first.grant.id
        await db.commit()

    assert not await confirm(sessions, target, authz, START)
    assert (await service.apply(first)).processed == first.outbox_ids
    first_confirmation = clock.tick()
    assert await confirm(sessions, target, authz, first_confirmation)
    async with (
        tenant_session(OWNER, maker=sessions) as renewer,
        tenant_session(OWNER, maker=sessions) as sweeper,
    ):
        waiter_pid = await sweeper.scalar(text("SELECT pg_backend_pid()"))
        assert waiter_pid is not None
        clock.now = renewed_at
        renewed = await service.grant(
            renewer,
            OWNER,
            target,
            GrantRequest("member", "user", OTHER_USER_ID, expires_at=new_deadline),
        )
        assert renewed.grant.id == grant_id
        state_after_renewal = await revocation_state(renewer)
        pending = asyncio.create_task(service.expire(sweeper, grant_id))
        assert await commit_after_lock_wait(renewer, waiter_pid, pending) is None
        await sweeper.commit()

    assert not await confirm(sessions, target, authz, renewed_at)
    async with tenant_session(OWNER, maker=sessions) as db:
        active = await db.get(ResourceGrant, grant_id)
        assert active is not None and active.state == "active" and active.expires_at == new_deadline
        [previous] = await member_periods(db, target.resource_id)
        assert (previous.joined_at, previous.ended_at) == (first_confirmation, old_deadline)
        assert await revocation_state(db) == state_after_renewal

    assert (await service.apply(renewed)).processed == renewed.outbox_ids
    confirmed_at = clock.tick(60)
    assert await confirm(sessions, target, authz, confirmed_at)
    async with tenant_session(OWNER, maker=sessions) as db:
        closed, current = await member_periods(db, target.resource_id)
        assert closed.id == previous.id
        assert current.id != closed.id and current.ended_at is None
        assert (current.joined_at, current.valid_until) == (confirmed_at, new_deadline)
        assert await revocation_state(db) == state_after_renewal
    assert first.outbox_ids and renewed.outbox_ids
    with lab.admin.connect() as inspector:
        queued = set(
            inspector.scalars(
                select(AuthzOutbox.id).where(
                    AuthzOutbox.tuple_key.endswith(f" room:{target.resource_id}")
                )
            )
        )
    assert queued == set(first.outbox_ids + renewed.outbox_ids)


@pytest.mark.parametrize("group_was_confirmed", [False, True], ids=["new-group", "confirmed-group"])
async def test_concurrent_group_share_and_direct_revoke_preserve_only_confirmed_access(
    sessions: async_sessionmaker[AsyncSession], group_was_confirmed: bool
) -> None:
    service, authz, clock = await room_services(sessions)
    async with tenant_session(OWNER, maker=sessions) as db:
        target = await create_room(db)
        group = Group(
            org_id=OWNER.org_id, tenant_id=OWNER.tenant_id, name=f"Group for {target.resource_id}"
        )
        db.add(group)
        await db.flush()
        db.add(
            GroupMember(
                org_id=OWNER.org_id,
                tenant_id=OWNER.tenant_id,
                group_id=group.id,
                user_id=OTHER_USER_ID,
            )
        )
        direct = await service.grant(
            db, OWNER, target, GrantRequest("manager", "user", OTHER_USER_ID)
        )
        first_grants = [direct]
        if group_was_confirmed:
            first_grants.append(
                await service.grant(db, OWNER, target, GrantRequest("member", "group", group.id))
            )
        await db.commit()

    for grant in first_grants:
        assert (await service.apply(grant)).processed == grant.outbox_ids
    assert await confirm(sessions, target, authz, START)
    async with tenant_session(OWNER, maker=sessions) as db:
        [original] = await member_periods(db, target.resource_id)
    async with (
        tenant_session(OWNER, maker=sessions) as sharer,
        tenant_session(OWNER, maker=sessions) as revoker,
    ):
        waiter_pid = await revoker.scalar(text("SELECT pg_backend_pid()"))
        assert waiter_pid is not None
        clock.now = START + MINUTE
        shared = await service.grant(
            sharer, OWNER, target, GrantRequest("editor", "group", group.id)
        )
        pending = asyncio.create_task(service.revoke(revoker, OWNER, direct.grant.id))
        revoked = await commit_after_lock_wait(sharer, waiter_pid, pending)
        await revoker.commit()

    assert not await confirm(sessions, target, authz, clock.now)
    async with tenant_session(OWNER, maker=sessions) as db:
        [previous] = await member_periods(db, target.resource_id)
        assert previous.id == original.id
        assert previous.ended_at == (None if group_was_confirmed else clock.now)
    assert (await service.apply(shared)).processed == shared.outbox_ids
    assert (await service.apply(revoked)).processed == revoked.outbox_ids
    confirmed_at = clock.tick(60)
    assert await confirm(sessions, target, authz, confirmed_at)
    async with tenant_session(OWNER, maker=sessions) as db:
        history = await member_periods(db, target.resource_id)
        if group_was_confirmed:
            [current] = history
            assert current.id == original.id
        else:
            closed, current = history
            assert closed.id == original.id and current.id != original.id
            assert current.joined_at == confirmed_at
        assert current.ended_at is None
        member = unit_context(OTHER_USER_ID)
        role = await effective_room_role(db, member, target.resource_id, now=confirmed_at)
        assert role == "editor"
