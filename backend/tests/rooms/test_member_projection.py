"""A Room membership period starts only after the user's current read permission is confirmed."""

from collections.abc import Sequence
from datetime import UTC, datetime, timedelta
from uuid import UUID

import anyio
import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.authz.client import CheckQuery, Consistency
from app.authz.outbox import TupleOp, enqueue
from app.authz.resource_lifecycle import on_resource_created
from app.authz.room_membership import effective_room_role
from app.authz.room_membership_drain import drain_room_memberships
from app.authz.service import AuthzService
from app.authz.tuple_types import RelationTuple
from app.database import platform_sessions
from app.models.authz import ResourceGrant
from app.models.organization_group import Group, GroupMember
from app.models.room import Room
from app.models.user import User
from app.services.room_membership import confirm_room_members, room_people
from tests.authz.d04_support import OTHER_USER_ID, seed_scope
from tests.authz.membership_sync_testkit import drain
from tests.authz.unit_scope_fixture import TEST_ORG_ID, TEST_TENANT_ID, unit_context
from tests.conftest import TEST_USER_ID, TestSession
from tests.rooms.member_period_fixture import Projection, confirm, periods, source_changed

START = datetime(2030, 1, 1, tzinfo=UTC)
MINUTE = timedelta(minutes=1)


async def test_confirmation_timeout_releases_only_the_external_check(
    db: AsyncSession, room: Room, monkeypatch: pytest.MonkeyPatch
) -> None:
    entered = anyio.Event()

    async def delayed_check(
        self: Projection, queries: Sequence[CheckQuery], *, consistency: Consistency
    ) -> tuple[bool, ...]:
        entered.set()
        await anyio.sleep(5)
        return tuple(True for _ in queries)

    monkeypatch.setattr(Projection, "batch_check", delayed_check)
    authz = AuthzService(Projection(), mode="enforce")
    deadline = anyio.current_time() + 0.3
    assert not await confirm_room_members(db, room, authz, deadline=deadline)
    assert entered.is_set()
    assert await db.scalar(select(Room.id).where(Room.id == room.id)) == room.id


@pytest.fixture
async def room(db: AsyncSession) -> Room:
    await seed_scope(db)
    room = Room(tenant_id=TEST_TENANT_ID, org_id=TEST_ORG_ID, user_id=TEST_USER_ID)
    db.add(room)
    await db.flush()
    return room


def share(
    room: Room, user: UUID = OTHER_USER_ID, *, kind: str = "user", role: str = "member"
) -> ResourceGrant:
    return ResourceGrant(
        org_id=room.org_id,
        tenant_id=room.tenant_id,
        resource_type="room",
        resource_id=room.id,
        principal_id=user,
        principal_type=kind,
        relation=role,
        granted_at=START,
    )


async def add_group(db: AsyncSession, room: Room) -> Group:
    group = Group(org_id=room.org_id, tenant_id=room.tenant_id, name="Participants")
    db.add(group)
    await db.flush()
    db.add(
        GroupMember(
            org_id=room.org_id, tenant_id=room.tenant_id, group_id=group.id, user_id=OTHER_USER_ID
        )
    )
    db.add(share(room, group.id, kind="group"))
    return group


async def queue_member(
    db: AsyncSession, user_id: UUID, kind: str, target_id: UUID, source_table: str, source_id: UUID
) -> None:
    member = RelationTuple(f"user:{user_id}", "member", f"{kind}:{target_id}")
    await enqueue(
        db, [TupleOp("write", member)], source_table=source_table, source_id=source_id, now=START
    )


@pytest.mark.parametrize("source", ["owner", "direct", "group", "organization", "tenant"])
async def test_new_period_waits_for_the_relevant_projection_and_fresh_permission(
    db: AsyncSession, room: Room, source: str
) -> None:
    user_id = TEST_USER_ID if source == "owner" else OTHER_USER_ID
    remote = Projection(visible={f"user:{user_id}"})
    if source == "owner":
        assert (await on_resource_created(db, room, mode="enforce", now=START)).outbox_ids
    elif source == "group":
        group = await add_group(db, room)
        await queue_member(db, user_id, "group", group.id, "group_members", group.id)
    else:
        grant = share(room)
        db.add(grant)
        await db.flush()
        if source == "direct":
            await queue_member(db, user_id, "room", room.id, "resource_grants", grant.id)
        elif source == "organization":
            await queue_member(
                db, user_id, source, room.org_id, "organization_members", room.org_id
            )
        else:
            await queue_member(
                db, user_id, source, room.tenant_id, "tenant_members", room.tenant_id
            )
    await source_changed(db, room, remote, START)
    assert await periods(room, user_id) == []
    assert not await confirm(room, remote, START + MINUTE)
    assert not remote.checks
    assert await periods(room, user_id) == []

    assert await drain(remote, now=START + 2 * MINUTE) > 0
    assert await confirm(room, remote, START + 3 * MINUTE)
    [new] = await periods(room, user_id)
    assert new.joined_at.replace(tzinfo=UTC) == START + 3 * MINUTE
    [view] = [q for q in remote.checks if q.user == f"user:{user_id}"]
    assert view.object == f"room:{room.id}"
    assert view.context["current_time"] == (START + 3 * MINUTE).isoformat().replace("+00:00", "Z")


@pytest.mark.parametrize("loss", ["direct_revoke", "account_suspend"])
async def test_delayed_rejoin_starts_a_new_period_only_when_read_access_returns(
    db: AsyncSession, room: Room, loss: str
) -> None:
    remote = Projection(visible={f"user:{OTHER_USER_ID}"})
    first_grant = share(room)
    db.add(first_grant)
    await source_changed(db, room, remote, START)
    assert await confirm(room, remote, START + MINUTE)
    [first] = await periods(room, OTHER_USER_ID)

    account = await db.get(User, OTHER_USER_ID)
    assert account is not None
    if loss == "direct_revoke":
        first_grant.state = "revoked"
    else:
        account.is_active = False
    await source_changed(db, room, remote, START + 2 * MINUTE)
    if loss == "direct_revoke":
        db.add(share(room))
    else:
        account.is_active = True
    await source_changed(db, room, remote, START + 3 * MINUTE)
    [closed] = await periods(room, OTHER_USER_ID)
    assert closed.id == first.id and closed.ended_at is not None
    assert closed.ended_at.replace(tzinfo=UTC) == START + 2 * MINUTE
    assert await confirm(room, remote, START + 4 * MINUTE)
    _, rejoined = await periods(room, OTHER_USER_ID)
    assert rejoined.id != first.id and rejoined.joined_at.replace(tzinfo=UTC) == START + 4 * MINUTE


@pytest.mark.parametrize("allowed_after_downgrade", [True, False])
@pytest.mark.parametrize("replacement", ["group", "direct"])
async def test_removing_last_confirmed_grant_before_replacement_lands_splits_the_period(
    db: AsyncSession, room: Room, replacement: str, allowed_after_downgrade: bool
) -> None:
    remote = Projection(visible={f"user:{OTHER_USER_ID}"})
    manager = share(room, role="manager")
    db.add(manager)
    await source_changed(db, room, remote, START)
    assert await confirm(room, remote, START + MINUTE)
    [original] = await periods(room, OTHER_USER_ID)
    if replacement == "group":
        group = await add_group(db, room)
        await queue_member(db, OTHER_USER_ID, "group", group.id, "group_members", group.id)
    else:
        new_direct = share(room)
        db.add(new_direct)
        await db.flush()
        await queue_member(db, OTHER_USER_ID, "room", room.id, "resource_grants", new_direct.id)
    await source_changed(db, room, remote, START + MINUTE)
    manager.state = "revoked"
    await source_changed(db, room, remote, START + 2 * MINUTE)
    assert not await confirm(room, remote, START + 3 * MINUTE)
    [waiting] = await periods(room, OTHER_USER_ID)
    assert waiting.id == original.id and waiting.ended_at is not None
    assert waiting.ended_at.replace(tzinfo=UTC) == START + 2 * MINUTE

    assert await drain(remote, now=START + 4 * MINUTE) == 1
    if not allowed_after_downgrade:
        remote.visible.clear()
    assert await confirm(room, remote, START + 5 * MINUTE)
    closed, *later = await periods(room, OTHER_USER_ID)
    assert closed.id == original.id and closed.ended_at == waiting.ended_at
    if allowed_after_downgrade:
        [newly_confirmed] = later
        assert newly_confirmed.id != closed.id and newly_confirmed.ended_at is None
        assert newly_confirmed.joined_at.replace(tzinfo=UTC) == START + 5 * MINUTE
    else:
        assert later == []


async def test_already_expired_source_cannot_start_a_period_on_delayed_confirmation(
    db: AsyncSession, room: Room
) -> None:
    remote = Projection(visible={f"user:{OTHER_USER_ID}"})
    transient = share(room)
    transient.expires_at = START + MINUTE
    db.add(transient)
    await source_changed(db, room, remote, START)
    assert await confirm(room, remote, START + 2 * MINUTE)
    assert await periods(room, OTHER_USER_ID) == []


async def test_existing_members_role_only_increases_after_the_new_grant_is_confirmed(
    db: AsyncSession, room: Room
) -> None:
    remote = Projection(visible={f"user:{OTHER_USER_ID}"})
    await add_group(db, room)
    await source_changed(db, room, remote, START)
    assert await confirm(room, remote, START + MINUTE)
    [original] = await periods(room, OTHER_USER_ID)
    manager = share(room, role="manager")
    db.add(manager)
    await db.flush()
    edge = RelationTuple(f"user:{OTHER_USER_ID}", "manager", f"room:{room.id}")
    await enqueue(
        db,
        [TupleOp("write", edge)],
        source_table="resource_grants",
        source_id=manager.id,
        now=START,
    )
    await source_changed(db, room, remote, START + 2 * MINUTE)
    assert not await confirm(room, remote, START + 3 * MINUTE)

    member = unit_context(OTHER_USER_ID)
    when = START + 3 * MINUTE
    [person] = await room_people(db, room, include_shared=True, now=when)
    assert (person.role, person.sources) == ("member", ("group",))
    assert await effective_room_role(db, member, room.id, now=when, confirmed_only=True) == "member"
    assert await drain(remote, now=when) == 1
    assert await confirm(room, remote, START + 4 * MINUTE)
    [person] = await room_people(db, room, include_shared=True, now=START + 4 * MINUTE)
    assert (person.role, person.sources) == ("manager", ("direct", "group"))
    [continuous] = await periods(room, OTHER_USER_ID)
    assert continuous.id == original.id and continuous.ended_at is None


@pytest.mark.parametrize("eventual_allow", [True, False])
async def test_worker_retries_timeout_and_records_only_a_settled_allow_without_room_reads(
    db: AsyncSession, room: Room, eventual_allow: bool
) -> None:
    remote = Projection(visible={f"user:{OTHER_USER_ID}"}, unavailable=True)
    db.add(share(room))
    await source_changed(db, room, remote, START)
    sessions = platform_sessions("authz.outbox_drain", maker=TestSession)
    authz = AuthzService(remote, mode="enforce")
    assert await drain_room_memberships(sessions, authz, now=START + MINUTE) == 1
    assert remote.checks
    assert await periods(room, OTHER_USER_ID) == []
    remote.unavailable = False
    if not eventual_allow:
        remote.visible.clear()
    assert await drain_room_memberships(sessions, authz, now=START + 2 * MINUTE) == 1
    assert await drain_room_memberships(sessions, authz, now=START + 3 * MINUTE) == 0
    history = await periods(room, OTHER_USER_ID)
    if eventual_allow:
        [retried] = history
        assert retried.joined_at.replace(tzinfo=UTC) == START + 2 * MINUTE
    else:
        assert history == []
