"""A pending Room projection can depend on directory tuples and revocation markers."""

from datetime import UTC, datetime, timedelta
from uuid import uuid4

import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from app.authz.outbox import TupleOp, enqueue
from app.authz.room_projection_pending import room_projection_pending
from app.authz.tuple_types import RelationTuple
from app.models.authz import AuthzOutbox, AuthzRevocation
from app.models.organization_group import Group
from app.models.room import Room
from tests.authz.d04_support import OTHER_ORG_ID, OTHER_USER_ID, seed_scope
from tests.authz.unit_scope_fixture import TEST_ORG_ID, TEST_TENANT_ID
from tests.conftest import TEST_USER_ID

NOW = datetime(2030, 1, 1, tzinfo=UTC)


@pytest.fixture
async def room(db: AsyncSession) -> Room:
    await seed_scope(db)
    room = Room(user_id=TEST_USER_ID, tenant_id=TEST_TENANT_ID, org_id=TEST_ORG_ID)
    db.add(room)
    await db.flush()
    return room


async def test_only_pending_room_and_directory_edges_delay_confirmation(
    db: AsyncSession, room: Room
) -> None:
    group = Group(name="Editors", tenant_id=TEST_TENANT_ID, org_id=TEST_ORG_ID)
    sibling_group = Group(name="Editors", tenant_id=TEST_TENANT_ID, org_id=OTHER_ORG_ID)
    db.add_all([group, sibling_group])
    await db.flush()
    user = f"user:{TEST_USER_ID}"
    other = f"user:{OTHER_USER_ID}"
    org = f"organization:{TEST_ORG_ID}"
    tenant = f"tenant:{TEST_TENANT_ID}"
    group_ref = f"group:{group.id}"
    retry_at = NOW + timedelta(minutes=5)
    cases = [
        (other, "editor", f"room:{room.id}", True),  # Former grantee absent from current paths.
        (user, "owner", f"room:{uuid4()}", False),
        (user, "member", org, True),
        (user, "builder", org, True),
        (f"{group_ref}#member", "admin", org, True),
        (user, "member", tenant, True),
        (tenant, "tenant", org, True),
        (user, "member", group_ref, True),
        (other, "member", group_ref, False),
        (user, "member", f"group:{sibling_group.id}", False),
        (user, "member", f"organization:{OTHER_ORG_ID}", False),
        (user, "admin", f"tenant:{uuid4()}", False),
        (user, "cap_create_agent", org, False),
    ]
    for subject, relation, target, pending in cases:
        item = RelationTuple(subject, relation, target)
        [row_id] = await enqueue(
            db,
            [TupleOp("delete", item)],
            source_table="membership",
            source_id=uuid4(),
            now=retry_at,
        )
        assert await room_projection_pending(db, room, now=NOW) is pending, item
        queued = await db.get(AuthzOutbox, row_id)
        assert queued is not None
        queued.processed_at = retry_at
        await db.flush()
        assert not await room_projection_pending(db, room, now=retry_at), item


async def test_only_unfinalized_markers_for_room_or_affected_candidate_delay_confirmation(
    db: AsyncSession, room: Room
) -> None:
    owner = f"user:{TEST_USER_ID}"
    other = f"user:{OTHER_USER_ID}"
    org = f"organization:{TEST_ORG_ID}"
    room_ref = f"room:{room.id}"
    cases = [
        (TEST_ORG_ID, "ownership", owner, room_ref, True),
        (TEST_ORG_ID, "grant", other, room_ref, True),
        (TEST_ORG_ID, "group_member", owner, org, True),
        (TEST_ORG_ID, "capability", owner, org, True),
        (TEST_ORG_ID, "role", other, org, False),
        (TEST_ORG_ID, "grant", owner, f"agent:{uuid4()}", False),
        (OTHER_ORG_ID, "membership", owner, f"organization:{OTHER_ORG_ID}", False),
    ]
    for org_id, scope, subject, target, pending in cases:
        marker = AuthzRevocation(
            tenant_id=TEST_TENANT_ID, org_id=org_id, scope=scope, subject=subject, object=target
        )
        db.add(marker)
        await db.flush()
        assert await room_projection_pending(db, room, now=NOW) is pending, (scope, subject, target)
        marker.finalized_at = NOW
        await db.flush()
        assert not await room_projection_pending(db, room, now=NOW)
