"""A queued reassignment holds the requester's price consent until its inbox delivery."""

from decimal import Decimal
from uuid import UUID, uuid4

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.database import tenant_session
from app.exceptions import ConflictError
from app.models.conversation import ROOM_SOURCE, Conversation
from app.models.conversation_run import ConversationRun
from app.models.conversation_run_input import ConversationRunInput
from app.models.model import Model
from app.models.room_work import RoomAssignment
from app.models.room_work_command import RoomWorkCommand
from app.models.room_work_execution import RoomDelivery, RoomExecutionBinding
from app.services.room_work import admit_room_request, dispatch_room_assignment
from app.services.room_work_commands import advance_room_work_command, apply_room_work_command
from app.services.room_work_queue import ready_room_assignment_ids
from tests.conftest import TestSession
from tests.rooms.direct_work_fixture import DirectWork, make_direct_message, make_direct_work


async def _submit(db: AsyncSession, scene: DirectWork, agent_id: UUID) -> RoomAssignment:
    message = await make_direct_message(db, scene.room, scene.period, [agent_id])
    request = await admit_room_request(
        db, scene.actor, message_id=message.id, agent_ids=[agent_id], authz=scene.authz
    )
    assignment = (
        await db.scalars(select(RoomAssignment).where(RoomAssignment.request_id == request.id))
    ).one()
    await db.commit()
    return assignment


@pytest.mark.parametrize("restore_price", [False, True], ids=["changed", "restored"])
async def test_queued_reassignment_rechecks_consent_before_releasing_agent(
    db: AsyncSession, *, restore_price: bool
) -> None:
    scene = await make_direct_work(db, agent_count=2)
    source, target = scene.agents
    model = await db.get_one(Model, target.model_id)
    approved_price = Decimal("0.00000100")
    model.cost_per_input_token = approved_price
    await db.commit()
    original = await _submit(db, scene, source.id)
    blocker = await _submit(db, scene, target.id)
    reassignment = await apply_room_work_command(
        db,
        scene.actor,
        scene.room.id,
        original.task_id,
        expected_assignment_id=original.id,
        operation="reassign",
        client_request_id=uuid4(),
        target_agent_id=target.id,
        authz=scene.authz,
    )
    await db.commit()
    await advance_room_work_command(db, reassignment.id, authz=scene.authz)
    await db.commit()
    command = await db.get_one(RoomWorkCommand, reassignment.id, populate_existing=True)
    assert command.status == "applied" and command.result_assignment_id is not None
    assigned_id = command.result_assignment_id
    queued = await db.get_one(RoomAssignment, assigned_id)
    assert (queued.agent_id, queued.status, queued.wait_reason) == (target.id, "queued", "turn")
    follower = await _submit(db, scene, target.id)
    assert follower.status == "queued" and follower.request_id != queued.request_id
    await apply_room_work_command(
        db,
        scene.actor,
        scene.room.id,
        blocker.task_id,
        expected_assignment_id=blocker.id,
        operation="cancel",
        client_request_id=uuid4(),
        authz=scene.authz,
    )
    model.cost_per_input_token = approved_price * 2
    await db.commit()

    async with tenant_session(scene.actor, maker=TestSession) as dispatcher:
        assert list(await dispatcher.scalars(ready_room_assignment_ids())) == [assigned_id]
        with pytest.raises(ConflictError) as stale:
            await dispatch_room_assignment(dispatcher, assigned_id, authz=scene.authz)
        assert stale.value.code == "ROOM_WORK_STALE"
        await dispatcher.rollback()
    if restore_price:
        model.cost_per_input_token = approved_price
        await db.commit()

    from app.services.room_work_dispatch_denial import settle_queued_dispatch_denial

    async with tenant_session(scene.actor, maker=TestSession) as settlement:
        settled = await settle_queued_dispatch_denial(
            settlement, scene.actor, assigned_id, stale.value, authz=scene.authz
        )
        assert settled is (not restore_price)
        await settlement.commit()

    await db.refresh(queued)
    assert queued.binding_id is None
    receipt = (
        await db.scalars(select(RoomDelivery).where(RoomDelivery.assignment_id == assigned_id))
    ).one()
    assert (receipt.binding_id, receipt.conversation_id, receipt.input_id) == (None, None, None)
    assert receipt.status == ("pending" if restore_price else "failed")
    assert queued.status == ("queued" if restore_price else "rejected")
    assert await db.get(ConversationRunInput, receipt.id) is None
    assert await db.scalar(select(ConversationRun.id)) is None
    bindings = list(await db.scalars(select(RoomExecutionBinding)))
    assert {row.id for row in bindings} == {blocker.binding_id, original.binding_id}
    hidden = select(Conversation.id).where(Conversation.source == ROOM_SOURCE)
    assert set(await db.scalars(hidden)) == {row.conversation_id for row in bindings}

    expected_head = assigned_id if restore_price else follower.id
    assert list(await db.scalars(ready_room_assignment_ids())) == [expected_head]
    delivered = await dispatch_room_assignment(db, expected_head, authz=scene.authz)
    await db.commit()
    assert delivered.status == "accepted" and delivered.input_id is not None
    inbox = await db.get_one(ConversationRunInput, delivered.input_id)
    assert (inbox.agent_id, inbox.sender_task_id) == (target.id, delivered.task_id)
