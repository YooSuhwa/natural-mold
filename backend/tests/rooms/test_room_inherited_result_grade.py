"""A model checkpoint retains the audience of any requester-only instruction in it."""

from uuid import uuid4

import pytest
from httpx import AsyncClient

from app.authz.organization_execution_gateway import acquire_execution_proof
from app.authz.room_execution_scope import recheck_room_execution
from app.chat_recovery.fence import run_fence_scope
from app.conversation_gate import room_model_supplements as delivery
from app.database import bind_tenant
from app.models.conversation_run import ConversationRun
from app.models.room_work import RoomAssignment, RoomRequest
from app.services.conversation_run_state import transition_run
from tests.conftest import TestSession
from tests.rooms.direct_work_fixture import DirectWork
from tests.rooms.room_model_supplement_fixture import start_supplement_room
from tests.rooms.room_result_grade_fixture import assert_run_output_grade
from tests.rooms.test_room_followup_versions import _replacement  # noqa: PLC2701
from tests.rooms.test_room_retry_versions import _send, _start_first_run, scene  # noqa: PLC2701

__all__ = ["scene"]


async def test_retry_reusing_a_privately_steered_checkpoint_stays_requester_only(
    scene: DirectWork, client: AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    room, policy, fence = await start_supplement_room(scene, client, monkeypatch, "off")
    result = await _send(
        client,
        scene,
        "room_followup",
        uuid4(),
        assignmentId=str(room.assignment_id),
        text="Include my private revision notes.",
    )
    assert result["assignmentId"] == str(room.assignment_id)
    call_id = uuid4()
    with run_fence_scope(fence):
        async with delivery.room_supplements(
            room, policy, answered=frozenset(), call_id=call_id
        ) as messages:
            assert [message.content for message in messages] == [
                "Include my private revision notes."
            ]
            async with TestSession() as db:
                await recheck_room_execution(db, room, authz=scene.authz)
                await acquire_execution_proof(db, room)
                assert await delivery.reserve_locked_supplements(db, room)
                await db.commit()
            await delivery.confirm_supplement_reply(
                room, call_id=call_id, reply_id="incorporated-the-private-revision"
            )
    async with TestSession() as db:
        await bind_tenant(db, scene.actor)
        original = await db.get_one(RoomAssignment, room.assignment_id)
        request = await db.get_one(RoomRequest, original.request_id)
        await transition_run(db, await db.get_one(ConversationRun, fence.run_id), "completed")
        await db.commit()

    new = await _replacement(
        scene,
        client,
        original,
        "room_retry",
        assignmentId=str(original.id),
        messageId=str(request.message_id),
        expectedVersion=1,
    )
    run_id, _ = await _start_first_run(scene, new.id)
    async with TestSession() as db:
        current = await db.get_one(RoomAssignment, new.id)
        assert current.binding_id == original.binding_id
        assert current.supplement_id is None and current.room_output_public_eligible
        await assert_run_output_grade(db, run_id, at_claim=False, current=False)
