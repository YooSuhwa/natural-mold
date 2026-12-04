from uuid import uuid4

import pytest
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.authz.conversation_agent_checks import bind_request_authz
from app.authz.room_execution_context import RoomExecutionContext
from app.models.conversation_run import ConversationRun
from app.models.conversation_run_input import ConversationRunInput
from app.models.room_work import RoomAssignment
from app.models.room_work_execution import RoomAssignmentRun, RoomDelivery
from app.services import conversation_run_queue_worker as worker
from app.services import conversation_run_queue_worker_metadata as metadata
from app.services.room_queue_binding import pending_room_input
from app.services.room_work import admit_room_request
from tests.conftest import TestSession
from tests.rooms.direct_work_fixture import make_direct_work


@pytest.mark.asyncio
async def test_native_queue_claims_only_the_input_admitted_to_the_current_room_slot(
    db: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    work = await make_direct_work(db)
    await bind_request_authz(work.authz)
    request = await admit_room_request(
        db, work.actor, message_id=work.message.id, agent_ids=[work.agents[0].id]
    )
    delivery = await db.scalar(select(RoomDelivery).where(RoomDelivery.request_id == request.id))
    assert delivery and delivery.input_id and delivery.conversation_id
    conversation_id, input_id = delivery.conversation_id, delivery.input_id
    # An arbitrary native queue row can share the same actor, agent and conversation.
    # Even at a higher priority it does not come from the room's accepted delivery.
    unrelated = ConversationRunInput(
        conversation_id=conversation_id,
        user_id=work.actor.user_id,
        agent_id=work.agents[0].id,
        client_request_id=str(uuid4()),
        source="chat",
        input_payload={"messages": []},
        priority=100,
        position=2,
        status="pending",
    )
    db.add(unrelated)
    await db.commit()
    monkeypatch.setattr(worker, "async_session", TestSession)
    launched = []

    async def capture_launch(input_id):
        launched.append(input_id)

    monkeypatch.setattr(worker, "launch_claimed_input", capture_launch)
    claimed = await worker.dispatch_next_for_conversation(conversation_id)
    assert claimed and claimed.id == input_id and claimed.run_id
    assert launched == [input_id]
    assert await worker.dispatch_next_for_conversation(conversation_id) is None
    await db.refresh(unrelated)
    assert unrelated.run_id is None and unrelated.status == "pending"
    run = await db.get_one(ConversationRun, claimed.run_id)
    mapping = await db.scalar(select(RoomAssignmentRun).where(RoomAssignmentRun.run_id == run.id))
    assert (
        mapping and mapping.input_id == input_id and mapping.assignment_id == delivery.assignment_id
    )
    assert run.source == "chat" and run.run_source == "CHAT"
    assert run.metadata_json and run.metadata_json["room_assignment_id"] == str(
        mapping.assignment_id
    )
    identity = await metadata.load_queue_input_identity(db, input_id)
    assert identity
    target = await metadata.authorize_queue_target(db, identity, run)
    assert isinstance(target.context, RoomExecutionContext)
    assert (target.context.input_id, target.context.run_id) == (input_id, run.id)
    assert await db.scalar(select(func.count()).select_from(ConversationRun)) == 1


@pytest.mark.asyncio
async def test_old_delivery_cannot_restart_after_assignment_loses_the_room_slot(
    db: AsyncSession,
) -> None:
    work = await make_direct_work(db)
    await bind_request_authz(work.authz)
    request = await admit_room_request(
        db, work.actor, message_id=work.message.id, agent_ids=[work.agents[0].id]
    )
    delivery = await db.scalar(select(RoomDelivery).where(RoomDelivery.request_id == request.id))
    assert delivery and delivery.conversation_id and delivery.input_id
    assert await pending_room_input(db, delivery.conversation_id) == delivery.input_id
    assignment = await db.get_one(RoomAssignment, delivery.assignment_id)
    assignment.status = "waiting"
    assignment.wait_reason = "held"
    await db.flush()
    assert await pending_room_input(db, delivery.conversation_id) is None
    assert await db.scalar(select(func.count()).select_from(RoomAssignmentRun)) == 0
