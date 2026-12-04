"""A queued supplement belongs to one native delivery and cannot mutate its accepted input."""

from uuid import UUID, uuid4

from httpx import AsyncClient
from sqlalchemy import func, select

from app.models.conversation_run_input import ConversationRunInput
from app.models.room_work import RoomAssignment
from app.models.room_work_execution import RoomAssignmentRun, RoomDelivery
from app.services.room_followup_active import queued_followup_available
from tests.conftest import TestSession
from tests.rooms.direct_work_fixture import DirectWork
from tests.rooms.room_result_grade_fixture import assert_run_output_grade
from tests.rooms.test_room_message_commands import send
from tests.rooms.test_room_retry_versions import _send, _start_first_run
from tests.rooms.test_room_retry_versions import scene as scene


def _single_content(row: ConversationRunInput) -> str:
    assert isinstance(row.input_payload, dict)
    messages = row.input_payload["messages"]
    assert isinstance(messages, list) and len(messages) == 1
    message = messages[0]
    assert isinstance(message, dict) and message["role"] == "user"
    assert isinstance(message["content"], str)
    return message["content"]


async def test_queued_supplements_arrive_in_order_only_on_the_selected_target(
    scene: DirectWork, client: AsyncClient
) -> None:
    root_body = "Read the room brief."
    post = await _send(
        client,
        scene,
        "room_post",
        uuid4(),
        text=root_body,
        recipientIds=[{"kind": "agent", "id": str(a.id)} for a in scene.agents],
    )
    assert post.get("status") == "accepted", post
    ids = post["assignmentIds"]
    assert isinstance(ids, list) and len(ids) == 2
    initial, sibling = [UUID(str(item)) for item in ids]
    async with TestSession() as db:
        for attempt in (initial, sibling):
            assert await queued_followup_available(db, await db.get_one(RoomAssignment, attempt))
    first, second = "Review the first annex.", "Review the second annex."
    key = uuid4()
    ack = await send(
        client,
        str(scene.room.id),
        "room_followup",
        key=str(key),
        assignmentId=str(initial),
        text=first,
    )
    assert ack.status_code == 200, ack.text
    command = await _send(
        client, scene, "room_followup", key, assignmentId=str(initial), text=first
    )
    assert command == await _send(
        client, scene, "room_followup", key, assignmentId=str(initial), text=first
    )
    assert (
        await _send(client, scene, "room_followup", key, assignmentId=str(initial), text=second)
    ) == {"http": 409}
    assert (
        await _send(client, scene, "room_followup", uuid4(), assignmentId=str(initial), text=second)
    ).get("status") == "accepted"
    async with TestSession() as db:
        assert (
            await db.scalar(
                select(func.count())
                .select_from(RoomAssignmentRun)
                .where(RoomAssignmentRun.assignment_id.in_((initial, sibling)))
            )
            == 0
        )
        assert (
            await db.scalar(
                select(func.count())
                .select_from(RoomDelivery)
                .where(
                    RoomDelivery.assignment_id.in_((initial, sibling)),
                    RoomDelivery.input_id.is_not(None),
                )
            )
            == 0
        )
    sibling_run, sibling_input = await _start_first_run(scene, sibling)
    target_run, input_id = await _start_first_run(scene, initial)
    async with TestSession() as db:
        await assert_run_output_grade(db, sibling_run, at_claim=True, current=True)
        await assert_run_output_grade(db, target_run, at_claim=False, current=False)
        original = await db.get_one(ConversationRunInput, input_id)
        other = await db.get_one(ConversationRunInput, sibling_input)
        assert _single_content(original) == "\n\n".join((root_body, first, second))
        assert _single_content(other) == root_body
        attempt = await db.get_one(RoomAssignment, initial)
        assert not await queued_followup_available(db, attempt)
        assert attempt.requester_supplement_consumed
        assert not (await db.get_one(RoomAssignment, sibling)).requester_supplement_consumed
        assert (
            await db.scalar(
                select(RoomAssignmentRun.turn_kind).where(
                    RoomAssignmentRun.assignment_id == initial
                )
            )
            == "requester"
        )
        assert (
            await db.scalar(
                select(func.count())
                .select_from(RoomAssignmentRun)
                .where(RoomAssignmentRun.assignment_id == initial)
            )
            == 1
        )


async def test_queued_supplements_share_the_native_input_byte_limit(
    scene: DirectWork, client: AsyncClient
) -> None:
    from app.models.room_supplement import RoomSupplement

    post = await _send(
        client,
        scene,
        "room_post",
        uuid4(),
        text="Collect the edits.",
        recipientIds=[{"kind": "agent", "id": str(agent.id)} for agent in scene.agents],
    )
    ids = post.get("assignmentIds")
    assert isinstance(ids, list) and len(ids) == 2
    addressed = str(ids[0])
    # Each command satisfies the Room field limit independently. UTF-8 is three bytes here.
    piece = "가" * 16000
    for _ in range(5):
        receipt = await _send(
            client, scene, "room_followup", uuid4(), assignmentId=addressed, text=piece
        )
        assert receipt.get("status") == "accepted", receipt
    key = uuid4()
    refused = await send(
        client,
        str(scene.room.id),
        "room_followup",
        key=str(key),
        assignmentId=addressed,
        text=piece,
    )
    assert (
        refused.status_code == 422
        and refused.json()["error"]["code"] == "CONVERSATION_GATE_LIMIT_EXCEEDED"
    )
    async with TestSession() as db:
        assert (
            await db.scalar(
                select(func.count()).where(RoomSupplement.assignment_id == UUID(addressed))
            )
            == 5
        )
    corrected = await _send(
        client, scene, "room_followup", key, assignmentId=addressed, text="마지막 보충입니다."
    )
    assert corrected.get("status") == "accepted", corrected


async def test_changed_queued_supplement_cannot_start_the_accepted_input(
    scene: DirectWork, client: AsyncClient
) -> None:
    import pytest
    from sqlalchemy.exc import IntegrityError

    from app.authz.room_execution_scope import room_context_for_input
    from app.conversation_gate.decisions import GateReason, GateRejected
    from app.models.room_supplement import RoomSupplement
    from app.services.conversation_run_queue_claim import claim_next_input
    from app.services.room_work import dispatch_room_assignment

    posted = await _send(
        client,
        scene,
        "room_post",
        uuid4(),
        text="Read the project annex.",
        recipientIds=[{"kind": "agent", "id": str(agent.id)} for agent in scene.agents],
    )
    ids = posted.get("assignmentIds")
    assert isinstance(ids, list) and len(ids) == 2
    target = UUID(str(ids[0]))
    ack = await _send(
        client,
        scene,
        "room_followup",
        uuid4(),
        assignmentId=str(target),
        text="Use the published version.",
    )
    assert ack.get("status") == "accepted", ack
    async with TestSession() as db:
        delivery = await dispatch_room_assignment(db, target, authz=scene.authz)
        assert delivery.input_id is not None and delivery.conversation_id is not None
        input_id = delivery.input_id
        await db.commit()
        row = (
            await db.scalars(select(RoomSupplement).where(RoomSupplement.assignment_id == target))
        ).one()
        row.body = "A different supplemental value."
        with pytest.raises(IntegrityError, match="Invalid Room supplement"):
            await db.commit()
        await db.rollback()
        saved = await db.get_one(ConversationRunInput, input_id)
        saved.input_payload = {
            "messages": [{"role": "user", "content": "A mismatched queue copy."}]
        }
        await db.commit()
    async with TestSession() as db:
        context = await room_context_for_input(db, input_id, actor=scene.actor, authz=scene.authz)
        with pytest.raises(GateRejected) as rejected:
            await claim_next_input(db, conversation_id=context.conversation_id, context=context)
        assert rejected.value.reason == GateReason.INVALID_ADMISSION
        await db.rollback()
        assert (
            await db.scalar(select(func.count()).where(RoomAssignmentRun.assignment_id == target))
            == 0
        )
        assert (await db.get_one(ConversationRunInput, input_id)).run_id is None
