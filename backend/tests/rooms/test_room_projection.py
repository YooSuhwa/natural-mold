"""Room ACL rows project the same tuples during lifecycle writes and scoped rebuilds."""

from uuid import UUID, uuid4

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.authz.fake import FakeTupleStore
from app.authz.membership_projection import GroupSubject, UserSubject, project
from app.authz.outbox import process_outbox
from app.authz.reconcile import reconcile_store
from app.authz.resource_lifecycle import on_owner_changed, on_resource_created, on_resource_deleted
from app.authz.tuple_loaders import ResourceScope, resource_scope
from app.authz.tuple_snapshot import load_snapshot
from app.authz.tuple_types import RelationTuple
from app.authz.tuples import expected_tuples
from app.models.authz import AuthzRevocation, ResourceGrant
from app.models.room import Room, RoomAgent
from tests.authz.grant_testkit import START, World, seed_world
from tests.authz.reconcile_testkit import age_activity
from tests.authz.revocation_testkit import _fresh_pending_hint  # noqa: F401 - autouse
from tests.conftest import TestSession


async def _room(db: AsyncSession, world: World) -> Room:
    room = Room(org_id=world.ctx.org_id, tenant_id=world.tenant, user_id=world.ctx.user_id)
    db.add(room)
    await db.flush()
    return room


def _share(world: World, room_id: UUID, *, group: bool = False) -> ResourceGrant:
    return ResourceGrant(
        org_id=world.ctx.org_id,
        tenant_id=world.tenant,
        resource_type="room",
        resource_id=room_id,
        relation="editor" if group else "member",
        principal_type="group" if group else "user",
        principal_id=world.group if group else world.member,
    )


async def test_lifecycle_projects_owner_transfer_and_soft_delete_under_marker(db: AsyncSession):
    world, store = await seed_world(db), FakeTupleStore()
    room = await _room(db, world)
    obj = f"room:{room.id}"
    org = RelationTuple(f"organization:{world.ctx.org_id}", "org", obj)
    owner = RelationTuple(f"user:{world.ctx.user_id}", "owner", obj)
    await on_resource_created(db, room, mode="enforce", now=START)
    await db.commit()
    await process_outbox(TestSession, store, now=START)
    assert store.stored() == {org, owner}

    room.user_id = world.member
    await on_owner_changed(db, room, previous_owner_id=world.ctx.user_id, mode="enforce", now=START)
    await db.commit()
    await process_outbox(TestSession, store, now=START)
    assert store.stored() == {org, RelationTuple(f"user:{world.member}", "owner", obj)}

    grant = _share(world, room.id, group=True)
    db.add(grant)
    await db.flush()
    await store.write([RelationTuple(f"group:{world.group}#member", "editor", obj)])
    room.deleted_at = START
    change = await on_resource_deleted(db, room, mode="enforce", now=START)
    await db.commit()
    assert grant.state == "revoked"
    marker = await db.scalar(select(AuthzRevocation).where(AuthzRevocation.scope == "resource"))
    assert marker is not None and marker.object == obj and marker.subject == "*"
    assert marker.finalized_at is None
    assert len(change.outbox_ids) == 3
    await process_outbox(TestSession, store, now=START)
    assert not store.stored()
    await db.refresh(marker)
    assert marker.finalized_at is not None


async def test_legacy_deletion_retires_room_shares_without_enqueuing(db: AsyncSession):
    world = await seed_world(db)
    room = await _room(db, world)
    grant = _share(world, room.id)
    db.add(grant)
    room.deleted_at = START
    change = await on_resource_deleted(db, room, mode="legacy", now=START)
    await db.commit()
    assert grant.state == "revoked" and grant.revoked_at == START
    assert change.outbox_ids == ()


async def test_archived_read_grants_and_scoped_repair_after_soft_delete(db: AsyncSession):
    world, store = await seed_world(db), FakeTupleStore()
    room = await _room(db, world)
    room.archived_at = START
    group = _share(world, room.id, group=True)
    direct = _share(world, room.id)
    missing = _share(world, uuid4())
    foreign = _share(world, room.id)
    foreign.org_id, foreign.principal_id = world.other_ctx.org_id, world.outsider
    agent = RoomAgent(
        org_id=world.ctx.org_id,
        tenant_id=world.tenant,
        room_id=room.id,
        agent_id=world.agent,
        agent_id_snapshot=world.agent,
        agent_name_snapshot="Agent 01",
        agent_owner_id_snapshot=world.ctx.user_id,
    )
    db.add_all((group, direct, missing, foreign, agent))
    await db.commit()
    assert await resource_scope(db, "room", room.id) == ResourceScope(
        world.ctx.org_id, world.tenant, archived=True
    )
    obj = f"room:{room.id}"
    grants = {
        RelationTuple(f"group:{world.group}#member", "editor", obj),
        RelationTuple(f"user:{world.member}", "member", obj),
    }
    expected = grants | {
        RelationTuple(f"organization:{world.ctx.org_id}", "org", obj),
        RelationTuple(f"user:{world.ctx.user_id}", "owner", obj),
    }
    snapshot = await load_snapshot(db, tenant_id=world.tenant)
    projected = set(expected_tuples(snapshot, now=START))
    assert {t for t in projected if t.object.startswith("room:")} == expected
    assert not {
        t for t in projected if t.object == f"agent:{world.agent}" and t.relation == "consumer"
    }
    subjects = [
        GroupSubject(world.ctx.org_id, world.group),
        UserSubject(world.tenant, world.member),
    ]
    assert {
        t for t in (await project(db, subjects, now=START)).tuples if t.object.startswith("room:")
    } == grants

    fill = await reconcile_store(
        TestSession, store, mode="fill", drain=True, org_id=world.ctx.org_id, now=START
    )
    assert fill.failed == 0
    assert {t for t in store.stored() if t.object.startswith("room:")} == expected
    await age_activity(db)
    # Simulate a missed lifecycle hook with surviving grants and stale stored tuples.
    room.deleted_at = START
    await db.commit()
    assert await resource_scope(db, "room", room.id) is None
    assert not {t for t in (await project(db, subjects, now=START)).tuples if t.object == obj}
    repair = await reconcile_store(
        TestSession, store, mode="repair", drain=True, org_id=world.ctx.org_id, now=START
    )
    assert (repair.extra, repair.queued, repair.failed) == (4, 4, 0)
    assert not {t for t in store.stored() if t.object == obj}
