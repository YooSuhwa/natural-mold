"""Two requesters contend for one room agent through separate PostgreSQL connections."""

import asyncio

from sqlalchemy import select, text, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from app.database import tenant_session
from app.models.authz import ResourceGrant
from app.models.room_work import RoomAssignment
from app.services.room_work_queue import claim_room_assignment_slot, ready_room_assignment_ids
from tests.authz.d04_support import OTHER_USER_ID
from tests.authz.i06_rls_lab import RlsLab, async_url
from tests.authz.test_ag_ui_command_receipt_integration import lab as lab
from tests.authz.test_ag_ui_command_receipt_integration import sessions as sessions
from tests.authz.unit_scope_fixture import unit_context
from tests.integration.test_room_grant_period_concurrency import commit_after_lock_wait
from tests.rooms.direct_work_fixture import make_direct_work
from tests.rooms.member_period_fixture import seed_confirmed_membership
from tests.rooms.test_room_work_queue import queued


async def test_two_requesters_serialize_in_fifo_order_while_another_agent_runs(
    lab: RlsLab, sessions: async_sessionmaker[AsyncSession]
) -> None:
    peer = unit_context(OTHER_USER_ID)
    admin = create_async_engine(async_url(lab.admin_url))
    try:
        async with AsyncSession(admin, expire_on_commit=False) as seed:
            work = await make_direct_work(seed, agent_count=2)
            room = work.room
            seed.add(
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
            [peer_period] = await seed_confirmed_membership(seed, peer.user_id, room)
            shared_agent, independent_agent = work.agents
            head = await queued(seed, room, work.period, shared_agent.id, number=1)
            next_up = await queued(seed, room, peer_period, shared_agent.id, number=2, seconds=1)
            independent = await queued(seed, room, peer_period, independent_agent.id, number=3)
            await seed.commit()
    finally:
        await admin.dispose()

    # Even the first worker to acquire the lock cannot jump the older request.
    async with tenant_session(peer, maker=sessions) as early:
        assert set(await early.scalars(ready_room_assignment_ids())) == {head.id, independent.id}
        assert not await claim_room_assignment_slot(early, next_up.id, context=peer)
        await early.commit()

    async with (
        tenant_session(work.actor, maker=sessions) as holder,
        tenant_session(peer, maker=sessions) as waiter,
    ):
        assert await claim_room_assignment_slot(holder, head.id, context=work.actor)
        waiter_pid = await waiter.scalar(text("SELECT pg_backend_pid()"))
        assert isinstance(waiter_pid, int)
        contender = asyncio.create_task(
            claim_room_assignment_slot(waiter, next_up.id, context=peer)
        )
        assert not await commit_after_lock_wait(holder, waiter_pid, contender)
        assert await claim_room_assignment_slot(waiter, independent.id, context=peer)
        await waiter.commit()

    running = select(RoomAssignment.id).where(RoomAssignment.status == "running")
    async with tenant_session(work.actor, maker=sessions) as release:
        assert set(await release.scalars(running)) == {head.id, independent.id}
        await release.execute(
            update(RoomAssignment)
            .where(RoomAssignment.id == head.id)
            .values(status="waiting", wait_reason="approval")
        )
        await release.commit()

    async with tenant_session(peer, maker=sessions) as retry:
        assert list(await retry.scalars(ready_room_assignment_ids())) == [next_up.id]
        assert await claim_room_assignment_slot(retry, next_up.id, context=peer)
        await retry.commit()
        assert set(await retry.scalars(running)) == {next_up.id, independent.id}
