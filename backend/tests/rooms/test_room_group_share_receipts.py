"""A share receipt covers the exact group and every eligible member of that group."""

from datetime import UTC, datetime
from typing import TypedDict
from uuid import UUID

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.authz.outbox import TupleOp, enqueue, process_outbox
from app.authz.room_share_confirmation import (
    RoomShareDenied,
    confirm_room_share,
    room_share_projection_status,
)
from app.authz.service import AuthzService
from app.authz.tuple_types import RelationTuple
from app.database import platform_sessions
from app.exceptions import AppError
from app.models.authz import ResourceGrant
from app.models.organization_group import Group, GroupMember
from app.models.room import Room
from tests.authz.d04_support import OTHER_ORG_ID, OTHER_USER_ID, seed_scope
from tests.authz.unit_scope_fixture import TEST_ORG_ID, TEST_TENANT_ID
from tests.conftest import TEST_USER_ID, TestSession
from tests.rooms.member_period_fixture import Projection, periods, seed_confirmed_membership


class Receipt(TypedDict):
    tenant_id: UUID
    org_id: UUID
    room_id: UUID
    grant_id: UUID
    granted_at: datetime


@pytest.fixture
async def group_share(db: AsyncSession) -> tuple[Group, Room, Receipt]:
    await seed_scope(db)
    room = Room(user_id=TEST_USER_ID, tenant_id=TEST_TENANT_ID, org_id=TEST_ORG_ID)
    group = Group(name="Writers", tenant_id=TEST_TENANT_ID, org_id=TEST_ORG_ID)
    db.add_all([room, group])
    await db.flush()
    grant = ResourceGrant(
        tenant_id=room.tenant_id,
        org_id=room.org_id,
        resource_type="room",
        resource_id=room.id,
        principal_type="group",
        principal_id=group.id,
        relation="member",
    )
    db.add(grant)
    await db.commit()
    return (
        group,
        room,
        Receipt(
            tenant_id=room.tenant_id,
            org_id=room.org_id,
            room_id=room.id,
            grant_id=grant.id,
            granted_at=grant.granted_at,
        ),
    )


async def test_empty_group_receipt_waits_for_tuple_ack(
    db: AsyncSession, group_share: tuple[Group, Room, Receipt]
) -> None:
    group, room, receipt = group_share
    sessions = platform_sessions("authz.outbox_drain", maker=TestSession)
    projection = Projection(visible={f"user:{TEST_USER_ID}"})
    authz = AuthzService(projection, mode="enforce")
    item = RelationTuple(f"group:{group.id}#member", "member", f"room:{room.id}")
    [event_id] = await enqueue(
        db,
        [TupleOp("write", item)],
        source_table="resource_grants",
        source_id=receipt["grant_id"],
        now=datetime.now(UTC),
    )
    await db.commit()

    assert await room_share_projection_status(db, **receipt) == "pending"
    assert not await confirm_room_share(sessions, authz, **receipt, budget_seconds=0.04)
    await db.refresh(room, ["membership_check_at"])
    assert room.membership_check_at is not None
    assert not projection.stored()
    delivered = await process_outbox(sessions, projection, ids=[event_id])
    assert delivered.processed == (event_id,)
    assert projection.stored() == {item}
    assert await room_share_projection_status(db, **receipt) == "pending"
    assert await confirm_room_share(sessions, authz, **receipt)
    assert await room_share_projection_status(db, **receipt) == "confirmed"
    assert {query.user for query in projection.checks} == {f"user:{TEST_USER_ID}"}
    projection.checks.clear()
    assert await confirm_room_share(sessions, authz, **receipt)
    assert not projection.checks


async def test_group_receipt_denies_mixed_members_with_unrelated_confirmed_source(
    db: AsyncSession, group_share: tuple[Group, Room, Receipt]
) -> None:
    group, room, receipt = group_share
    direct = ResourceGrant(
        tenant_id=room.tenant_id,
        org_id=room.org_id,
        resource_type="room",
        resource_id=room.id,
        principal_type="user",
        principal_id=OTHER_USER_ID,
        relation="editor",
    )
    db.add(direct)
    [old] = await seed_confirmed_membership(db, OTHER_USER_ID, room)
    assert old.confirmed_sources == {f"direct:{direct.id}": None}
    db.add_all(
        GroupMember(
            tenant_id=room.tenant_id, org_id=room.org_id, group_id=group.id, user_id=user_id
        )
        for user_id in (TEST_USER_ID, OTHER_USER_ID)
    )
    room.membership_check_at = datetime.now(UTC)
    await db.commit()
    projection = Projection(visible={f"user:{TEST_USER_ID}"})
    authz = AuthzService(projection, mode="enforce")
    sessions = platform_sessions("authz.outbox_drain", maker=TestSession)

    with pytest.raises(RoomShareDenied) as denied:
        await confirm_room_share(sessions, authz, **receipt)
    assert denied.value.status == 409
    assert {query.user for query in projection.checks} == {
        f"user:{TEST_USER_ID}",
        f"user:{OTHER_USER_ID}",
    }
    [owner] = await periods(room, TEST_USER_ID)
    assert owner.confirmed_sources == {"owner": None, f"group:{receipt['grant_id']}": None}
    [withdrawn] = await periods(room, OTHER_USER_ID)
    assert withdrawn.id == old.id and withdrawn.ended_at is not None
    projection.checks.clear()
    for _ in range(2):
        assert await room_share_projection_status(db, **receipt) == "denied"
    await db.refresh(room, ["membership_check_at"])
    assert room.membership_check_at is None
    assert not projection.checks
    assert [p.id for p in await periods(room, TEST_USER_ID)] == [owner.id]
    assert [p.id for p in await periods(room, OTHER_USER_ID)] == [old.id]
    assert set(
        await db.scalars(select(ResourceGrant.id).where(ResourceGrant.resource_id == room.id))
    ) == {direct.id, receipt["grant_id"]}


@pytest.mark.parametrize("deleted", [True, False], ids=["deleted", "sibling-organization"])
async def test_empty_group_outside_receipt_scope_is_not_found(
    db: AsyncSession, group_share: tuple[Group, Room, Receipt], deleted: bool
) -> None:
    group, _, receipt = group_share
    if deleted:
        await db.delete(group)
    else:
        group.org_id = OTHER_ORG_ID
    await db.commit()
    grant = await db.get(ResourceGrant, receipt["grant_id"])
    assert grant is not None and grant.state == "active"
    projection = Projection()
    authz = AuthzService(projection, mode="enforce")
    sessions = platform_sessions("authz.outbox_drain", maker=TestSession)
    with pytest.raises(AppError) as poll:
        await room_share_projection_status(db, **receipt)
    with pytest.raises(AppError) as confirm:
        await confirm_room_share(sessions, authz, **receipt)
    assert poll.value.status == confirm.value.status == 404
    assert not projection.checks
