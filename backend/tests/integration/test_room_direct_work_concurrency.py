"""Competing admissions and dispatches of a two-agent Room message under PostgreSQL RLS."""

import asyncio
from uuid import UUID

import pytest
from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from app.database import tenant_session
from app.models.conversation import Conversation
from app.models.conversation_run_input import ConversationRunInput
from app.models.room_work import RoomAssignment, RoomRequest, RoomTask
from app.models.room_work_execution import RoomDelivery, RoomExecutionBinding
from app.services.room_work import admit_room_request, dispatch_room_assignment
from tests.authz.i06_rls_lab import RlsLab, async_url
from tests.authz.test_ag_ui_command_receipt_integration import lab as lab
from tests.authz.test_ag_ui_command_receipt_integration import sessions as sessions
from tests.integration.test_room_grant_period_concurrency import commit_after_lock_wait
from tests.rooms.direct_work_fixture import DirectWork, make_direct_work


@pytest.fixture
async def work(lab: RlsLab) -> DirectWork:
    admin = create_async_engine(async_url(lab.admin_url))
    try:
        async with AsyncSession(admin, expire_on_commit=False) as db:
            setup = await make_direct_work(db, agent_count=2)
            await db.commit()
            return setup
    finally:
        await admin.dispose()


async def test_competing_replays_freeze_one_set_and_dispatch_each_target_once(
    work: DirectWork, sessions: async_sessionmaker[AsyncSession]
) -> None:
    agent_ids = tuple(agent.id for agent in work.agents)
    async with (
        tenant_session(work.actor, maker=sessions) as first,
        tenant_session(work.actor, maker=sessions) as second,
    ):
        waiter_id = await second.scalar(text("SELECT pg_backend_pid()"))
        assert waiter_id is not None
        original = await admit_room_request(
            first, work.actor, message_id=work.message.id, agent_ids=agent_ids, authz=work.authz
        )
        replay = asyncio.create_task(
            admit_room_request(
                second,
                work.actor,
                message_id=work.message.id,
                agent_ids=agent_ids[::-1],
                authz=work.authz,
            )
        )
        confirmed = await commit_after_lock_wait(first, waiter_id, replay)
        assert confirmed.id == original.id
        await second.commit()

    async with tenant_session(work.actor, maker=sessions) as db:
        requests = await db.scalars(
            select(RoomRequest.id).where(RoomRequest.message_id == work.message.id)
        )
        assert requests.all() == [original.id]
        tasks = await db.scalars(select(RoomTask.id).where(RoomTask.request_id == original.id))
        attempts = list(
            await db.scalars(select(RoomAssignment).where(RoomAssignment.request_id == original.id))
        )
        assert len(attempts) == 2
        assert {row.agent_id for row in attempts} == set(agent_ids)
        assert {row.task_id for row in attempts} == set(tasks)
        assert len({row.task_id for row in attempts}) == 2
        pending = list(
            await db.scalars(select(RoomDelivery).where(RoomDelivery.request_id == original.id))
        )
        assert len(pending) == 2
        assert {item.assignment_id for item in pending} == {row.id for row in attempts}
        assert all(item.status == "pending" and item.input_id is None for item in pending)

    # Each target is picked up by two concurrent workers after the freeze commits.
    dispatches = [*attempts, *reversed(attempts)]
    start = asyncio.Barrier(len(dispatches))

    async def dispatch(assignment_id: UUID) -> UUID:
        async with tenant_session(work.actor, maker=sessions) as db:
            await db.connection()
            await start.wait()
            delivered = await dispatch_room_assignment(db, assignment_id, authz=work.authz)
            assert (delivered.assignment_id, delivered.status) == (assignment_id, "accepted")
            await db.commit()
            return delivered.id

    async with asyncio.timeout(20), asyncio.TaskGroup() as workers:
        deliveries = [workers.create_task(dispatch(attempt.id)) for attempt in dispatches]
    assert {job.result() for job in deliveries} == {item.id for item in pending}

    async with tenant_session(work.actor, maker=sessions) as db:
        accepted = list(
            await db.scalars(select(RoomDelivery).where(RoomDelivery.request_id == original.id))
        )
        assert len(accepted) == 2
        assert (
            len({row.input_id for row in accepted})
            == len({row.conversation_id for row in accepted})
            == 2
        )
        assert len({row.delivery_key for row in accepted}) == 2
        expected = {row.id: row for row in attempts}
        for row in accepted:
            assert row.binding_id and row.conversation_id and row.input_id
            binding = await db.get(RoomExecutionBinding, row.binding_id)
            conversation = await db.get(Conversation, row.conversation_id)
            inbox = list(
                await db.scalars(
                    select(ConversationRunInput).where(
                        ConversationRunInput.conversation_id == row.conversation_id
                    )
                )
            )
            assert binding is not None and conversation is not None
            attempt = expected[row.assignment_id]
            assert (binding.task_id, binding.agent_id, binding.conversation_id) == (
                attempt.task_id,
                attempt.agent_id,
                conversation.id,
            )
            assert (conversation.source, conversation.agent_id) == ("room", attempt.agent_id)
            [item] = inbox
            assert (item.id, item.agent_id, item.user_id) == (
                row.input_id,
                attempt.agent_id,
                work.actor.user_id,
            )
