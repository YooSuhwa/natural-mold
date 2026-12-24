"""Signed running Room instructions are single-send, fenced provider inputs."""

from uuid import uuid4

import pytest
from httpx import AsyncClient
from sqlalchemy import select

from app.authz.organization_execution_gateway import acquire_execution_proof
from app.authz.room_execution_scope import recheck_room_execution
from app.chat_recovery.fence import run_fence_scope
from app.conversation_gate import room_model_supplements as delivery
from app.conversation_gate.decisions import GateRejected
from app.models.room_supplement import RoomSupplement
from app.schemas.conversation_gate import (
    GateMode,
)
from tests.conftest import TestSession
from tests.rooms.direct_work_fixture import DirectWork
from tests.rooms.room_model_supplement_fixture import start_supplement_room
from tests.rooms.room_result_grade_fixture import assert_run_output_grade
from tests.rooms.test_room_retry_versions import _send, scene

__all__ = ["scene"]


@pytest.mark.parametrize("mode", ["off", "observe", "enforce"])
async def test_authenticated_running_supplements_are_ordered_and_never_redispatched(
    scene: DirectWork, client: AsyncClient, monkeypatch: pytest.MonkeyPatch, mode: GateMode
) -> None:
    room, policy, fence = await start_supplement_room(scene, client, monkeypatch, mode)
    run_id = fence.run_id

    async def post(body: str) -> None:
        accepted = await _send(
            client, scene, "room_followup", uuid4(), assignmentId=str(room.assignment_id), text=body
        )
        assert accepted.get("assignmentId") == str(room.assignment_id), accepted

    first, second = uuid4(), uuid4()
    await post("Include the draft for fixture@example.invalid")
    assert await delivery.has_pending_supplements(room)
    async with TestSession() as db:
        await assert_run_output_grade(db, run_id, at_claim=True, current=False)
    with run_fence_scope(fence):
        async with delivery.room_supplements(
            room, policy, answered=frozenset(), call_id=first
        ) as messages:
            assert len(messages) == 1 and "Include the draft" in str(messages[0].content)
            assert ("fixture@example.invalid" in str(messages[0].content)) == (mode != "enforce")
            async with TestSession() as db:
                await recheck_room_execution(db, room, authz=scene.authz)
                await acquire_execution_proof(db, room)
                assert await delivery.reserve_locked_supplements(db, room)
                await db.commit()
            async with TestSession() as db:
                await recheck_room_execution(db, room, authz=scene.authz)
                await acquire_execution_proof(db, room)
                with pytest.raises(GateRejected):
                    await delivery.reserve_locked_supplements(db, room)
            await delivery.confirm_supplement_reply(
                room, call_id=first, reply_id="first-checked-answer"
            )
        assert not await delivery.has_pending_supplements(room)
        with pytest.raises(GateRejected):
            async with delivery.room_supplements(
                room, policy, answered=frozenset(), call_id=uuid4()
            ):
                pytest.fail("worker recovery resent an ambiguous dispatch")

        await post("Then explain the forecast")
        async with delivery.room_supplements(
            room, policy, answered=frozenset({"first-checked-answer"}), call_id=second
        ) as messages:
            assert len(messages) == 1 and messages[0].content == "Then explain the forecast"
            async with TestSession() as db:
                await recheck_room_execution(db, room, authz=scene.authz)
                await acquire_execution_proof(db, room)
                assert await delivery.reserve_locked_supplements(db, room)
                await db.commit()
            await delivery.confirm_supplement_reply(
                room, call_id=second, reply_id="second-checked-answer"
            )
    async with TestSession() as db:
        await assert_run_output_grade(db, run_id, at_claim=True, current=False)
        rows = (await db.scalars(select(RoomSupplement).order_by(RoomSupplement.sequence_no))).all()
        assert [r.dispatched_model_call_id for r in rows] == [first, second]
        assert all(r.dispatched_run_id == run_id and r.dispatched_at for r in rows)
        assert all(r.confirmed_reply_digest for r in rows)


async def test_a_repeated_send_is_reserved_only_once(
    scene: DirectWork, client: AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    room, policy, fence = await start_supplement_room(scene, client, monkeypatch, "enforce")
    accepted = await _send(
        client,
        scene,
        "room_followup",
        uuid4(),
        assignmentId=str(room.assignment_id),
        text="Include the draft",
    )
    assert accepted.get("assignmentId") == str(room.assignment_id), accepted
    call = uuid4()

    async def reserve() -> bool:
        async with TestSession() as db:
            await recheck_room_execution(db, room, authz=scene.authz)
            await acquire_execution_proof(db, room)
            reserved = await delivery.reserve_locked_supplements(db, room)
            await db.commit()
            return reserved

    with run_fence_scope(fence):
        for _ in ("first request", "the same step asks again"):
            async with delivery.room_supplements(
                room, policy, answered=frozenset(), call_id=call
            ) as messages:
                assert [m.content for m in messages] == ["Include the draft"]
                assert await reserve()
                with pytest.raises(GateRejected):
                    await reserve()
        with pytest.raises(GateRejected):
            async with delivery.room_supplements(
                room, policy, answered=frozenset(), call_id=uuid4()
            ):
                pytest.fail("another step resent an unanswered dispatch")
