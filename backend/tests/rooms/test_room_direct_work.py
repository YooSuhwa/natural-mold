"""Direct admission binds a frozen Room posting to its authorized work and native inbox."""

from collections.abc import Sequence
from dataclasses import replace
from datetime import UTC, datetime
from uuid import UUID

import pytest
from sqlalchemy import select, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.authz.conversation_agent_checks import bind_request_authz
from app.authz.room_access import authorize_room
from app.authz.room_execution_scope import require_room_work_actor
from app.conversation_gate.decisions import GateReason, GateRejected
from app.exceptions import AppError
from app.models.authz import ResourceGrant
from app.models.conversation import Conversation
from app.models.conversation_run_input import ConversationRunInput
from app.models.room import RoomAgent
from app.models.room_work import RoomAssignment, RoomMessage, RoomRequest, RoomTask
from app.models.room_work_execution import RoomDelivery, RoomExecutionBinding
from app.services.room_work import admit_room_request, dispatch_room_assignment
from tests.authz.d04_support import OTHER_ORG_ID, OTHER_USER_ID
from tests.authz.unit_scope_fixture import unit_context
from tests.conftest import TestSession
from tests.rooms.direct_work_fixture import (
    DirectWork,
    direct_work_authz,
    make_direct_message,
    make_direct_work,
)
from tests.rooms.member_period_fixture import seed_confirmed_membership


async def admit(
    db: AsyncSession,
    work: DirectWork,
    *,
    message: RoomMessage | None = None,
    targets: Sequence[UUID] | None = None,
) -> RoomRequest:
    return await admit_room_request(
        db,
        work.actor,
        message_id=(message or work.message).id,
        agent_ids=[agent.id for agent in work.agents] if targets is None else targets,
        authz=work.authz,
    )


async def assert_no_work(db: AsyncSession) -> None:
    for model in (
        RoomRequest,
        RoomTask,
        RoomAssignment,
        RoomDelivery,
        RoomExecutionBinding,
        Conversation,
        ConversationRunInput,
    ):
        assert await db.scalar(select(model.id).limit(1)) is None, model.__tablename__


async def test_single_target_accepts_exactly_one_native_inbox_input_across_retries(
    db: AsyncSession,
) -> None:
    work = await make_direct_work(db)
    request = await admit(db, work)
    assert (request.message_id, request.requester_user_id, request.member_period_id) == (
        work.message.id,
        work.actor.user_id,
        work.period.id,
    )
    await db.commit()

    async with TestSession() as retry:
        assert (await admit(retry, work, targets=[work.agents[0].id] * 2)).id == request.id
        task = (await retry.scalars(select(RoomTask))).one()
        assignment = (await retry.scalars(select(RoomAssignment))).one()
        delivery = (await retry.scalars(select(RoomDelivery))).one()
        binding = (await retry.scalars(select(RoomExecutionBinding))).one()
        hidden = (await retry.scalars(select(Conversation))).one()
        queued = (await retry.scalars(select(ConversationRunInput))).one()
        assert task.request_id == assignment.request_id == binding.request_id == request.id
        assert assignment.task_id == binding.task_id == delivery.task_id == task.id
        assert delivery.assignment_id == assignment.id
        assert delivery.status == "accepted"
        assert delivery.binding_id == assignment.binding_id == binding.id
        assert delivery.id == delivery.input_id == queued.id
        assert queued.source == "chat" and queued.sender_task_id == task.id
        assert queued.delivery_key == delivery.delivery_key
        assert queued.admission_policy_version == work.message.policy_version
        assert queued.input_payload == {
            "messages": [{"role": "user", "id": str(queued.id), "content": work.message.body}]
        }
        assert queued.status == "pending" and queued.run_id is None
        assert (
            queued.conversation_id
            == binding.conversation_id
            == delivery.conversation_id
            == hidden.id
        )
        assert hidden.source == "room"
        assert hidden.user_id == queued.user_id == binding.requester_user_id == work.actor.user_id
        assert hidden.agent_id == queued.agent_id == binding.agent_id == work.agents[0].id
        assert hidden.tenant_id == work.actor.tenant_id and hidden.org_id == work.actor.org_id


async def test_targets_freeze_together_and_each_delivery_survives_worker_restart(
    db: AsyncSession,
) -> None:
    work = await make_direct_work(db, agent_count=2)
    first_agent, second_agent = work.agents
    request = await admit(db, work)
    assignments = {
        assignment.agent_id: assignment for assignment in await db.scalars(select(RoomAssignment))
    }
    assert set(assignments) == {first_agent.id, second_agent.id}
    assert {a.request_id for a in assignments.values()} == {request.id}
    assert len({a.task_id for a in assignments.values()}) == 2
    assert {a.status for a in assignments.values()} == {"queued"}
    assert {d.status for d in await db.scalars(select(RoomDelivery))} == {"pending"}
    assert await db.scalar(select(ConversationRunInput.id)) is None
    await db.commit()

    async with TestSession.begin() as replay:
        repeated = await admit(replay, work, targets=[second_agent.id, first_agent.id])
        assert repeated.id == request.id

    async with TestSession.begin() as first_worker:
        delivery = await dispatch_room_assignment(
            first_worker, assignments[first_agent.id].id, authz=work.authz
        )
        assert delivery.status == "accepted"
        first_id, first_input = delivery.id, delivery.input_id
        assert first_input is not None
        sibling = await first_worker.scalar(
            select(RoomDelivery).where(
                RoomDelivery.assignment_id == assignments[second_agent.id].id
            )
        )
        assert sibling is not None and sibling.status == "pending" and sibling.input_id is None

    async with TestSession.begin() as replacement:
        second = await dispatch_room_assignment(
            replacement, assignments[second_agent.id].id, authz=work.authz
        )
        assert second.status == "accepted" and second.input_id is not None
        assert second.input_id != first_input
        assert set(await replacement.scalars(select(ConversationRunInput.id))) == {
            first_input,
            second.input_id,
        }
        assert (
            len(set(await replacement.scalars(select(RoomExecutionBinding.conversation_id)))) == 2
        )
    async with TestSession.begin() as retry:
        retried = await dispatch_room_assignment(
            retry, assignments[first_agent.id].id, authz=work.authz
        )
        assert (retried.id, retried.input_id) == (first_id, first_input)

    async with TestSession.begin() as altered:
        with pytest.raises(AppError) as changed:
            await admit(altered, work, targets=[second_agent.id])
        assert (changed.value.status, changed.value.code) == (409, "ROOM_WORK_TARGETS_CHANGED")
        assert set(await altered.scalars(select(RoomAssignment.id))) == {
            a.id for a in assignments.values()
        }


async def test_busy_agent_retains_second_request_without_a_second_inbox_input(
    db: AsyncSession,
) -> None:
    work = await make_direct_work(db)
    first = await admit(db, work)
    await db.commit()
    message = await make_direct_message(db, work.room, work.period, [work.agents[0].id])
    second = await admit(db, work, message=message)
    await db.commit()
    assert second.id != first.id
    assignments = {a.request_id: a for a in await db.scalars(select(RoomAssignment))}
    assert assignments[first.id].status == "running"
    waiting = assignments[second.id]
    assert (waiting.status, waiting.wait_reason, waiting.binding_id) == ("queued", "turn", None)
    deliveries = {d.request_id: d for d in await db.scalars(select(RoomDelivery))}
    assert deliveries[first.id].status == "accepted"
    assert deliveries[second.id].status == "pending"
    assert deliveries[second.id].input_id is None
    assert list(await db.scalars(select(ConversationRunInput.id))) == [
        deliveries[first.id].input_id
    ]


async def test_another_confirmed_requester_cannot_adopt_the_authors_message(
    db: AsyncSession,
) -> None:
    work = await make_direct_work(db)
    other = unit_context(OTHER_USER_ID)
    grant = ResourceGrant(
        tenant_id=other.tenant_id,
        org_id=other.org_id,
        resource_type="room",
        resource_id=work.room.id,
        relation="member",
        principal_type="user",
        principal_id=other.user_id,
    )
    db.add_all(
        [
            grant,
            ResourceGrant(
                tenant_id=other.tenant_id,
                org_id=other.org_id,
                resource_type="agent",
                resource_id=work.agents[0].id,
                relation="consumer",
                principal_type="user",
                principal_id=other.user_id,
            ),
        ]
    )
    await seed_confirmed_membership(db, other.user_id, work.room)
    permissions = (
        ("can_view", f"room:{work.room.id}"),
        ("can_request", f"room:{work.room.id}"),
        ("can_run", f"agent:{work.agents[0].id}"),
    )
    authz = direct_work_authz(
        work.room,
        work.agents,
        extra=[(f"user:{other.user_id}", verb, ref) for verb, ref in permissions],
    )
    room, period, agent = await require_room_work_actor(
        db, other, work.room.id, work.agents[0].id, authz=authz
    )
    assert (room.id, period.user_id, agent.id) == (work.room.id, other.user_id, work.agents[0].id)
    with pytest.raises(AppError) as denied:
        await admit_room_request(
            db,
            other,
            message_id=work.message.id,
            agent_ids=[work.agents[0].id],
            authz=authz,
        )
    assert denied.value.status == 404
    await assert_no_work(db)

    # The same member may send their own message to this shared agent.
    await bind_request_authz(authz)
    own = await make_direct_message(db, work.room, period, [agent.id])
    await db.commit()
    request = await admit_room_request(
        db, other, message_id=own.id, agent_ids=[agent.id], authz=authz
    )
    assert request.member_period_id == period.id and request.requester_user_id == other.user_id
    [hidden] = list(await db.scalars(select(Conversation)))
    [queued] = list(await db.scalars(select(ConversationRunInput)))
    assert hidden.user_id == queued.user_id == other.user_id
    assert hidden.agent_id == queued.agent_id == agent.id


async def test_message_outside_actor_organization_is_hidden(db: AsyncSession) -> None:
    work = await make_direct_work(db)
    with pytest.raises(AppError) as hidden:
        await admit_room_request(
            db,
            replace(work.actor, org_id=OTHER_ORG_ID),
            message_id=work.message.id,
            agent_ids=[work.agents[0].id],
            authz=work.authz,
        )
    assert hidden.value.status == 404
    await assert_no_work(db)


async def test_prior_membership_period_cannot_start_work_after_rejoin(db: AsyncSession) -> None:
    work = await make_direct_work(db)
    work.period.ended_at = datetime.now(UTC)
    await db.flush()
    [new_period] = await seed_confirmed_membership(db, work.actor.user_id, work.room)
    assert work.message.member_period_id != new_period.id
    assert (
        await authorize_room(db, work.actor, work.room.id, "can_request", authz=work.authz)
    ).id == work.room.id
    with pytest.raises(GateRejected) as denied:
        await admit(db, work)
    assert denied.value.reason == GateReason.INVALID_ADMISSION
    await assert_no_work(db)


async def test_human_only_post_leaves_no_request_or_agent_work(db: AsyncSession) -> None:
    work = await make_direct_work(db, agent_count=0)
    with pytest.raises(AppError) as empty:
        await admit(db, work)
    assert (empty.value.status, empty.value.code) == (422, "ROOM_WORK_TARGETS_REQUIRED")
    await assert_no_work(db)


async def test_ungated_free_text_never_reaches_the_native_inbox(db: AsyncSession) -> None:
    work = await make_direct_work(db)
    work.message.body = "A message with no inspection receipt"
    work.message.body_digest = None
    await db.flush()
    with pytest.raises(GateRejected) as denied:
        await admit(db, work)
    assert denied.value.reason == GateReason.INVALID_ADMISSION
    await assert_no_work(db)


async def test_native_inbox_write_failure_rolls_back_single_target_and_allows_retry(
    concurrent_sqlite_sessions: None,
) -> None:
    async with TestSession() as seed:
        work = await make_direct_work(seed)
        await seed.commit()
    async with TestSession.begin() as prepare:
        await prepare.execute(
            text(
                "CREATE TRIGGER refuse_room_input BEFORE INSERT ON conversation_run_inputs "
                "BEGIN SELECT RAISE(ABORT, 'injected inbox failure'); END"
            )
        )
    with pytest.raises(IntegrityError, match="injected inbox failure"):
        async with TestSession.begin() as submit:
            await admit(submit, work)
    async with TestSession.begin() as observer:
        assert await observer.get(RoomMessage, work.message.id) is not None
        await assert_no_work(observer)
        await observer.execute(text("DROP TRIGGER refuse_room_input"))
    async with TestSession.begin() as retry:
        assert (await admit(retry, work)).message_id == work.message.id
        assert (await retry.scalars(select(ConversationRunInput))).one().status == "pending"


async def test_removed_target_blocks_the_whole_admission_before_any_target_runs(
    db: AsyncSession,
) -> None:
    work = await make_direct_work(db, agent_count=2)
    removed = await db.scalar(select(RoomAgent).where(RoomAgent.agent_id == work.agents[1].id))
    assert removed is not None
    await db.delete(removed)
    await db.flush()
    with pytest.raises(AppError) as denied:
        await admit(db, work)
    assert denied.value.status == 404
    await assert_no_work(db)


async def test_one_failed_target_leaves_its_committed_sibling_intact(
    db: AsyncSession,
) -> None:
    work = await make_direct_work(db, agent_count=2)
    await admit(db, work)
    assignments = {a.agent_id: a.id for a in await db.scalars(select(RoomAssignment))}
    good, removed = work.agents
    await db.commit()

    async with TestSession.begin() as submit:
        accepted = await dispatch_room_assignment(submit, assignments[good.id], authz=work.authz)
        assert accepted.status == "accepted" and accepted.input_id is not None
        first_input_id = accepted.input_id
    async with TestSession.begin() as editor:
        row = (
            await editor.scalars(select(RoomAgent).where(RoomAgent.agent_id == removed.id))
        ).one()
        await editor.delete(row)
    with pytest.raises(AppError) as unavailable:
        async with TestSession.begin() as worker:
            await dispatch_room_assignment(worker, assignments[removed.id], authz=work.authz)
    assert unavailable.value.status == 404

    async with TestSession() as observer:
        assert list(await observer.scalars(select(ConversationRunInput.id))) == [first_input_id]
        rows = {d.assignment_id: d for d in await observer.scalars(select(RoomDelivery))}
        assert rows[assignments[good.id]].input_id == first_input_id
        assert rows[assignments[removed.id]].input_id is None
