"""Room detail uses the issuer's checked answer shape and never opens it on the summary."""

from dataclasses import replace
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from app.approvals.room_recording import RoomNativeQuestion, product_question_value
from app.authz.room_work_audience import RoomWaitAudience
from app.config import settings
from app.conversation_gate.decisions import GateReason, GateRejected
from app.services.room_answer_source import RoomAnswerSlot, stale_answer
from app.services.room_timeline_answers import pending_wait_controls
from app.services.room_timeline_scope import timeline_scope
from tests.rooms.direct_work_fixture import direct_work_authz
from tests.rooms.room_execution_fixture import seed_unit_room_execution
from tests.rooms.timeline_work_fixture import admit_room_execution_text


async def test_checked_option_and_connection_descriptor_are_exclusive_to_matching_details(
    db: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(settings, "conversation_gate_room_text_enabled", True)
    rows = await seed_unit_room_execution(db)
    await admit_room_execution_text(db, rows)
    service = direct_work_authz(rows.room, [rows.agent])
    detail = await timeline_scope(
        db, rows.actor, room_id=rows.room.id, assignment_id=rows.assignment.id, authz=service
    )
    target = RoomWaitAudience(rows.request.id, rows.assignment.id, uuid4(), "question")
    token = "f" * 64
    slot = RoomAnswerSlot(token, "option", "Which day?", ((0, "Monday"), (2, "Wednesday")))
    source = AsyncMock(return_value=slot)
    monkeypatch.setattr("app.services.room_timeline_answers.read_room_answer_slot", source)
    assert (
        await pending_wait_controls(db, rows.actor, replace(detail, assignment_id=uuid4()), target)
    ).can_decide is None
    assert (
        await pending_wait_controls(db, rows.actor, replace(detail, archived=True), target)
    ).can_decide is None
    source.assert_not_awaited()
    summary = await pending_wait_controls(
        db, rows.actor, replace(detail, assignment_id=None), target
    )
    assert summary.can_decide is True and summary.answer is None and summary.approval is None
    source.reset_mock()
    controls = await pending_wait_controls(db, rows.actor, detail, target)
    descriptor = controls.answer
    assert (
        controls.can_decide
        and descriptor
        and descriptor.model_dump(by_alias=True)
        == {
            "answerToken": token,
            "kind": "option",
            "allowsCustomText": True,
            "prompt": "Which day?",
            "options": [{"index": 0, "label": "Monday"}, {"index": 2, "label": "Wednesday"}],
        }
    )
    source.assert_awaited_once_with(
        db,
        rows.actor,
        room_id=rows.room.id,
        assignment_id=rows.assignment.id,
        wait_id=target.wait_id,
        authz=service,
    )
    connection = replace(target, kind="connection")
    assert (await pending_wait_controls(db, rows.actor, detail, connection)).can_decide is None
    source.return_value = RoomAnswerSlot(token, "connection", attempt=2)
    descriptor = (await pending_wait_controls(db, rows.actor, detail, connection)).answer
    assert descriptor and descriptor.model_dump(by_alias=True) == {
        "answerToken": token,
        "kind": "connection",
        "attempt": 2,
        "actions": ["retry", "skip", "cancel"],
    }
    long_question = "q" * 8000
    native = RoomNativeQuestion("test-native-slot", {}, (), long_question)
    source.return_value = RoomAnswerSlot(token, "text", product_question_value(native)["question"])
    descriptor = (await pending_wait_controls(db, rows.actor, detail, target)).answer
    assert descriptor and descriptor.kind == "text" and descriptor.prompt == long_question
    source.return_value = RoomAnswerSlot(token, "text", long_question + "x")
    assert (await pending_wait_controls(db, rows.actor, detail, target)).can_decide is None
    source.return_value = replace(slot, options=((0, "x" * 201),))
    assert (await pending_wait_controls(db, rows.actor, detail, target)).can_decide is None
    source.side_effect = stale_answer()
    assert (await pending_wait_controls(db, rows.actor, detail, target)).can_decide is None
    source.side_effect = GateRejected(GateReason.DETECTOR_UNAVAILABLE)
    with pytest.raises(GateRejected, match="보호 정책"):
        await pending_wait_controls(db, rows.actor, detail, target)
