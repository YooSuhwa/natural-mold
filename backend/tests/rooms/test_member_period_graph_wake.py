"""Reconcile repairs can restore effective access without changing a SQL source."""

from datetime import UTC, datetime, timedelta
from uuid import UUID, uuid4

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.authz.room_membership_wake import wake_projected_room_memberships
from app.authz.tuple_types import RelationTuple
from app.models.authz import ResourceGrant
from app.models.organization_group import Group, GroupMember
from app.models.room import Room, RoomMemberPeriod
from tests.authz.d04_support import OTHER_ORG_ID, OTHER_USER_ID, seed_scope
from tests.authz.unit_scope_fixture import TEST_ORG_ID, TEST_TENANT_ID
from tests.conftest import TEST_USER_ID

NOW = datetime(2030, 1, 1, tzinfo=UTC)


def _room(owner_id: UUID, org_id: UUID = TEST_ORG_ID) -> Room:
    return Room(
        tenant_id=TEST_TENANT_ID,
        org_id=org_id,
        user_id=owner_id,
        updated_at=NOW - timedelta(days=30),
    )


@pytest.mark.parametrize("path", ["organization_member", "organization_group_admin", "group_user"])
async def test_repair_wakes_owner_direct_and_group_sources_in_that_organization(
    db: AsyncSession, path: str
) -> None:
    await seed_scope(db)
    group = Group(tenant_id=TEST_TENANT_ID, org_id=TEST_ORG_ID, name="Room participants")
    owner = _room(OTHER_USER_ID)
    direct, from_group, unrelated = (_room(TEST_USER_ID) for _ in range(3))
    sibling = _room(OTHER_USER_ID, OTHER_ORG_ID)
    db.add_all([group, owner, direct, from_group, unrelated, sibling])
    await db.flush()
    uid = OTHER_USER_ID
    db.add(
        GroupMember(tenant_id=TEST_TENANT_ID, org_id=TEST_ORG_ID, group_id=group.id, user_id=uid)
    )
    for room, kind, principal in ((direct, "user", uid), (from_group, "group", group.id)):
        db.add(
            ResourceGrant(
                tenant_id=TEST_TENANT_ID,
                org_id=TEST_ORG_ID,
                resource_type="room",
                resource_id=room.id,
                principal_type=kind,
                principal_id=principal,
                relation="member",
            )
        )
    db.add(
        RoomMemberPeriod(
            tenant_id=TEST_TENANT_ID,
            org_id=TEST_ORG_ID,
            room_id=direct.id,
            user_id=uid,
            joined_at=NOW - timedelta(days=2),
            ended_at=NOW - timedelta(days=1),
        )
    )
    await db.flush()
    graph = {
        "organization_member": (f"user:{uid}", "member", f"organization:{TEST_ORG_ID}"),
        "organization_group_admin": (
            f"group:{group.id}#member",
            "admin",
            f"organization:{TEST_ORG_ID}",
        ),
        "group_user": (f"user:{uid}", "member", f"group:{group.id}"),
    }
    op = RelationTuple.of(*graph[path])
    version_query = select(Room.id, Room.updated_at)
    prior_versions = dict((await db.execute(version_query)).tuples().all())
    ids = await wake_projected_room_memberships(db, [op, op], now=NOW)
    assert ids == sorted((owner.id, direct.id, from_group.id))
    dirty = set(await db.scalars(select(Room.id).where(Room.membership_check_at == NOW)))
    assert dirty == set(ids)
    assert dict((await db.execute(version_query)).tuples().all()) == prior_versions


async def test_room_tuple_rechecks_only_its_live_room_and_ignores_irrelevant_governance(
    db: AsyncSession,
) -> None:
    await seed_scope(db)
    first, second, deleted = (_room(TEST_USER_ID) for _ in range(3))
    first.membership_check_at = NOW - timedelta(minutes=1)
    deleted.deleted_at = NOW
    db.add_all([first, second, deleted])
    await db.flush()
    changes = [
        RelationTuple.of(f"user:{TEST_USER_ID}", "owner", f"room:{room.id}")
        for room in (first, deleted)
    ]
    changes.extend(
        [
            RelationTuple.of(f"user:{TEST_USER_ID}", "admin", f"tenant:{TEST_TENANT_ID}"),
            RelationTuple.of(f"user:{TEST_USER_ID}", "owner", f"agent:{uuid4()}"),
        ]
    )
    assert await wake_projected_room_memberships(db, changes, now=NOW) == [first.id]
    old_due = await db.scalar(select(Room.membership_check_at).where(Room.id == first.id))
    assert old_due is not None and old_due.replace(tzinfo=UTC) == NOW - timedelta(minutes=1)


async def test_stale_group_delete_rechecks_formerly_visible_rooms_after_the_group_is_gone(
    db: AsyncSession,
) -> None:
    await seed_scope(db)
    first, other = (_room(TEST_USER_ID) for _ in range(2))
    db.add_all([first, other])
    await db.flush()
    for room, stop in ((first, None), (other, NOW - timedelta(days=1))):
        db.add(
            RoomMemberPeriod(
                tenant_id=TEST_TENANT_ID,
                org_id=TEST_ORG_ID,
                room_id=room.id,
                user_id=OTHER_USER_ID,
                joined_at=NOW - timedelta(days=2),
                ended_at=stop,
            )
        )
    await db.flush()
    removed = RelationTuple.of(f"user:{OTHER_USER_ID}", "member", f"group:{uuid4()}")
    assert await wake_projected_room_memberships(db, [removed], now=NOW) == [first.id]
