"""A room/agent shares its turn across requesters and gives ready resumes precedence."""

from datetime import UTC, datetime, timedelta
from uuid import UUID

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.authz import ResourceGrant
from app.models.room import Room, RoomAgent, RoomMemberPeriod
from app.models.room_work import RoomAssignment, RoomRequest, RoomTask
from app.services.room_work_queue import claim_room_assignment_slot, ready_room_assignment_ids
from app.services.rooms_participants import invite_agent
from tests.authz.d04_support import OTHER_USER_ID
from tests.authz.unit_scope_fixture import unit_context
from tests.rooms.direct_work_fixture import direct_work_authz, make_direct_message, make_direct_work
from tests.rooms.member_period_fixture import seed_confirmed_membership

QUEUED_AT = datetime(2026, 12, 1, tzinfo=UTC)


async def queued(
    db: AsyncSession,
    room: Room,
    period: RoomMemberPeriod,
    agent_id: UUID,
    *,
    number: int,
    seconds: int = 0,
) -> RoomAssignment:
    scope = {"room_id": room.id, "org_id": room.org_id, "tenant_id": room.tenant_id}
    roster = await db.scalar(
        select(RoomAgent).where(RoomAgent.room_id == room.id, RoomAgent.agent_id == agent_id)
    )
    assert roster is not None
    message = await make_direct_message(db, room, period, [agent_id])
    request = RoomRequest(
        **scope, message_id=message.id, requester_user_id=period.user_id, member_period_id=period.id
    )
    db.add(request)
    await db.flush()
    task = RoomTask(**scope, request_id=request.id, initial_room_agent_id=roster.id)
    db.add(task)
    await db.flush()
    assignment = RoomAssignment(
        **scope,
        id=UUID(int=number),
        request_id=request.id,
        task_id=task.id,
        room_agent_id=roster.id,
        agent_id=agent_id,
        identity_mode="fixed",
        credential_subject_user_id=roster.agent_owner_id_snapshot,
        attempt_no=1,
        status="queued",
        wait_reason="turn",
        queued_at=QUEUED_AT + timedelta(seconds=seconds),
    )
    db.add(assignment)
    await db.flush()
    return assignment


async def ready(db: AsyncSession) -> set[UUID]:
    return set(await db.scalars(ready_room_assignment_ids()))


async def test_failed_admission_rolls_back_its_slot_claim(db: AsyncSession) -> None:
    work = await make_direct_work(db)
    head = await queued(db, work.room, work.period, work.agents[0].id, number=1)
    head_id = head.id
    await db.commit()
    assert await claim_room_assignment_slot(db, head_id, context=work.actor)
    assert await ready(db) == set()
    await db.rollback()
    assert await ready(db) == {head_id}
    assert await claim_room_assignment_slot(db, head_id, context=work.actor)


async def test_fifo_across_requesters_with_ties(db: AsyncSession) -> None:
    work = await make_direct_work(db)
    room, agent = work.room, work.agents[0].id
    peer = unit_context(OTHER_USER_ID)
    db.add(
        ResourceGrant(
            tenant_id=peer.tenant_id,
            org_id=peer.org_id,
            principal_type="user",
            principal_id=peer.user_id,
            resource_type="room",
            resource_id=room.id,
            relation="member",
        )
    )
    [period] = await seed_confirmed_membership(db, peer.user_id, room)
    second = await queued(db, room, work.period, agent, number=30)
    latest = await queued(db, room, work.period, agent, number=10, seconds=1)
    first = await queued(db, room, period, agent, number=20)
    await db.commit()

    assert await ready(db) == {first.id}
    assert not await claim_room_assignment_slot(db, first.id, context=work.actor)
    assert not await claim_room_assignment_slot(db, second.id, context=work.actor)
    await db.commit()
    assert await claim_room_assignment_slot(db, first.id, context=peer)
    assert await claim_room_assignment_slot(db, first.id, context=peer)
    assert first.status == "running" and first.wait_reason is None
    assert await ready(db) == set()
    await db.commit()
    assert not await claim_room_assignment_slot(db, latest.id, context=work.actor)
    first.status = "completed"
    await db.flush()
    assert await ready(db) == {second.id}
    assert await claim_room_assignment_slot(db, second.id, context=work.actor)
    second.status = "completed"
    await db.flush()
    assert await ready(db) == {latest.id}


@pytest.mark.parametrize("reason", ["approval", "question", "connection"])
async def test_wait_releases_turn_and_ready_resume_preempts_next_request(
    db: AsyncSession, reason: str
) -> None:
    work = await make_direct_work(db)
    lane = (db, work.room, work.period, work.agents[0].id)
    paused = await queued(*lane, number=1)
    active = await queued(*lane, number=2)
    fresh = await queued(*lane, number=3)
    await db.commit()
    assert await claim_room_assignment_slot(db, paused.id, context=work.actor)
    paused.status, paused.wait_reason = "waiting", reason
    await db.flush()
    assert not await claim_room_assignment_slot(db, paused.id, context=work.actor)
    assert await ready(db) == {active.id}
    assert await claim_room_assignment_slot(db, active.id, context=work.actor)

    paused.status, paused.wait_reason = "queued", "turn"
    paused.queued_at = fresh.queued_at + timedelta(seconds=1)
    paused.queue_priority = 1
    await db.flush()
    assert not await claim_room_assignment_slot(db, paused.id, context=work.actor)
    active.status = "completed"
    await db.flush()
    assert await ready(db) == {paused.id}
    assert not await claim_room_assignment_slot(db, fresh.id, context=work.actor)
    assert await claim_room_assignment_slot(db, paused.id, context=work.actor)


async def test_lanes_are_independent_across_rooms_and_agents(db: AsyncSession) -> None:
    work = await make_direct_work(db, agent_count=2)
    first, second = work.agents
    room = Room(
        tenant_id=work.actor.tenant_id, org_id=work.actor.org_id, user_id=work.actor.user_id
    )
    db.add(room)
    [period] = await seed_confirmed_membership(db, work.actor.user_id, room)
    await invite_agent(
        db, work.actor, room, direct_work_authz(room, [first]), agent_id=first.id, role="member"
    )
    busy = await queued(db, work.room, work.period, first.id, number=1)
    same_room = await queued(db, work.room, work.period, second.id, number=2)
    same_agent = await queued(db, room, period, first.id, number=3)
    await db.commit()
    assert await claim_room_assignment_slot(db, busy.id, context=work.actor)
    assert await ready(db) == {same_agent.id, same_room.id}
    assert await claim_room_assignment_slot(db, same_room.id, context=work.actor)
    await db.commit()
    assert await claim_room_assignment_slot(db, same_agent.id, context=work.actor)
    assert await ready(db) == set()


async def test_stopping_work_holds_lane_until_ack_and_parked_or_superseded_work_stays_out(
    db: AsyncSession,
) -> None:
    work = await make_direct_work(db)
    lane = (db, work.room, work.period, work.agents[0].id)
    stopping = await queued(*lane, number=1)
    retired = await queued(*lane, number=2)
    retired.is_current = False
    parked = await queued(*lane, number=3)
    parked.status, parked.wait_reason = "waiting", "held"
    dependency = await queued(*lane, number=4)
    dependency.wait_reason = "dependency"
    following = await queued(*lane, number=5)
    await db.commit()
    assert await claim_room_assignment_slot(db, stopping.id, context=work.actor)
    stopping.wait_reason = "reassignment"
    await db.flush()
    assert await ready(db) == set()
    assert not await claim_room_assignment_slot(db, stopping.id, context=work.actor)
    assert not await claim_room_assignment_slot(db, following.id, context=work.actor)
    stopping.status, stopping.wait_reason = "canceled", None
    await db.flush()
    assert await ready(db) == {following.id}
    for skipped in (retired, parked, dependency, stopping):
        assert not await claim_room_assignment_slot(db, skipped.id, context=work.actor)
    assert await claim_room_assignment_slot(db, following.id, context=work.actor)
