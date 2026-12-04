"""A question or connection response belongs to its original requester and physical interrupt."""

from datetime import UTC, datetime, timedelta
from uuid import uuid4

import pytest
from sqlalchemy import inspect
from sqlalchemy.ext.asyncio import AsyncSession

from app.authz.room_access import room_not_found
from app.authz.room_execution_scope import room_context_for_question
from app.authz.room_execution_wait import (
    check_resumed_room_intent,
    check_room_question_wait,
    load_room_question_wait,
)
from app.conversation_runs.room_controls import ROOM_CONTROL_METADATA_KEY, ROOM_CONTROL_VERSION
from app.exceptions import NotFoundError
from app.guardrails.pinning import ADMISSION_METADATA_KEY
from app.models.conversation_run import ConversationRun
from app.models.conversation_run_input import ConversationRunInput
from app.models.room_journal import RoomCommandReceipt
from app.models.room_work_execution import RoomAssignmentRun
from app.models.room_work_wait import RoomQuestionWait
from tests.rooms.room_execution_fixture import ExecutionRows, seed_unit_room_execution


async def _question(db: AsyncSession, rows: ExecutionRows) -> RoomQuestionWait:
    wait = RoomQuestionWait(
        tenant_id=rows.actor.tenant_id,
        org_id=rows.actor.org_id,
        room_id=rows.room.id,
        request_id=rows.request.id,
        task_id=rows.task.id,
        assignment_id=rows.assignment.id,
        conversation_id=rows.conversation.id,
        run_id=rows.run.id,
        # One physical pause can expose both an approval and a second, named question.
        interrupt_id="question-2",
        target_user_id=rows.actor.user_id,
        kind="question",
        expires_at=datetime.now(UTC) + timedelta(hours=1),
    )
    db.add(wait)
    await db.flush()
    return wait


async def _respond(
    db: AsyncSession, rows: ExecutionRows, wait: RoomQuestionWait
) -> tuple[ConversationRun, ConversationRunInput]:
    parent = rows.run
    child = ConversationRun(
        tenant_id=parent.tenant_id,
        org_id=parent.org_id,
        agent_id=parent.agent_id,
        user_id=parent.user_id,
        conversation_id=parent.conversation_id,
        parent_run_id=parent.id,
        run_source="CHAT",
        source="resume",
        status="queued",
        is_active=True,
        interrupt_id=wait.interrupt_id,
        metadata_json={"resumed_interrupt_ids": [wait.interrupt_id]},
    )
    db.add(child)
    await db.flush()
    command = ConversationRunInput(
        run_id=child.id,
        conversation_id=parent.conversation_id,
        agent_id=parent.agent_id,
        user_id=parent.user_id,
        source="resume",
        status="claimed",
        position=2,
        client_request_id=f"command:{child.id}",
        input_payload={"sealed": "fixture-envelope"},
    )
    db.add(command)
    await db.flush()
    db.add(
        RoomAssignmentRun(
            tenant_id=rows.actor.tenant_id,
            org_id=rows.actor.org_id,
            room_id=rows.room.id,
            request_id=rows.request.id,
            task_id=rows.task.id,
            assignment_id=rows.assignment.id,
            binding_id=rows.binding.id,
            conversation_id=parent.conversation_id,
            run_id=child.id,
            input_id=command.id,
            parent_run_id=parent.id,
            request_run_number=2,
        )
    )
    await db.flush()
    wait.decided_at = datetime.now(UTC)
    wait.status = "resumed"
    wait.resumed_run_id = child.id
    await db.flush()
    return child, command


async def test_mixed_pause_requires_the_same_requester_and_consumable_question(
    db: AsyncSession,
) -> None:
    rows = await seed_unit_room_execution(db, waiting_approval=True)
    wait = await _question(db, rows)
    check_room_question_wait(wait, rows.run, rows.assignment, rows.actor.user_id, "decision")
    with pytest.raises(NotFoundError):
        check_room_question_wait(wait, rows.run, rows.assignment, uuid4(), "decision")

    wait.status = "answered"
    wait.decided_at = datetime.now(UTC)
    wait.answer_encrypted = "fixture-answer"
    await db.flush()
    wait_id = wait.id
    pinned = await load_room_question_wait(db, wait_id)
    assert pinned is not wait
    assert wait.answer_encrypted == "fixture-answer"
    assert "answer_encrypted" in inspect(pinned).unloaded
    with pytest.raises(NotFoundError):
        check_room_question_wait(pinned, rows.run, rows.assignment, rows.actor.user_id, "resume")
    rows.assignment.status = "running"
    rows.assignment.wait_reason = None
    check_room_question_wait(pinned, rows.run, rows.assignment, rows.actor.user_id, "resume")
    with pytest.raises(NotFoundError):
        check_room_question_wait(pinned, rows.run, rows.assignment, rows.actor.user_id, "decision")


@pytest.mark.parametrize("kind", ["question", "connection"])
async def test_history_rejects_legacy_wait_without_a_typed_requester_receipt(
    db: AsyncSession,
    kind: str,
) -> None:
    rows = await seed_unit_room_execution(db, waiting_approval=True, identity_mode="per_user")
    wait = await _question(db, rows)
    wait.kind = kind
    rows.run.interrupt_id = wait.interrupt_id
    await _respond(db, rows, wait)
    with pytest.raises(NotFoundError):
        await room_context_for_question(db, wait.id, actor=rows.actor, stage="history")


async def test_completed_question_history_requires_its_original_period_receipt(
    db: AsyncSession,
) -> None:
    from tests.rooms.test_room_execution_scope import enforced

    rows = await seed_unit_room_execution(db, waiting_approval=True)
    wait = await _question(db, rows)
    rows.run.interrupt_id = wait.interrupt_id
    rows.run.metadata_json = {
        ROOM_CONTROL_METADATA_KEY: ROOM_CONTROL_VERSION,
        ADMISSION_METADATA_KEY: {"surface": "room_text"},
    }
    await _respond(db, rows, wait)
    rows.assignment.status = "completed"
    rows.assignment.wait_reason = None
    receipt = RoomCommandReceipt(
        tenant_id=rows.actor.tenant_id,
        org_id=rows.actor.org_id,
        room_id=rows.room.id,
        actor_user_id=rows.actor.user_id,
        member_period_id=rows.period.id,
        command_id=uuid4(),
        operation="room_answer",
        digest_version="tenant-hmac-v1:test",
        request_digest="a" * 64,
        result={
            "waitId": str(wait.id),
            "requestId": str(rows.request.id),
            "taskId": str(rows.task.id),
            "assignmentId": str(rows.assignment.id),
        },
    )
    db.add(receipt)
    await db.flush()
    authz = enforced(rows)
    proof = await room_context_for_question(
        db, wait.id, actor=rows.actor, stage="history", authz=authz
    )
    assert proof.access == "history" and proof.question_id == wait.id
    with pytest.raises(NotFoundError):
        await room_context_for_question(
            db, wait.id, actor=rows.actor, stage="decision", authz=authz
        )
    receipt.member_period_id = uuid4()
    await db.flush()
    with pytest.raises(NotFoundError):
        await room_context_for_question(db, wait.id, actor=rows.actor, stage="history", authz=authz)


@pytest.mark.parametrize("receipt", ["approval", "expiry", "question"])
async def test_resume_keeps_its_submitted_interrupt_after_a_second_pause(
    db: AsyncSession, receipt: str
) -> None:
    rows = await seed_unit_room_execution(db, waiting_approval=True)
    wait = await _question(db, rows)
    child, command = await _respond(db, rows, wait)
    if receipt in ("approval", "expiry"):
        assert rows.approval is not None
        wait.status = "canceled"
        wait.resumed_run_id = None
        rows.approval.resumed_run_id = child.id
        rows.approval.status = "expired" if receipt == "expiry" else "approved"
        rows.approval.channel = "expiry" if receipt == "expiry" else "inbox"
        rows.approval.decided_by = None if receipt == "expiry" else rows.actor.user_id
        rows.approval.decided_at = datetime.now(UTC)
        child.metadata_json = {"resumed_interrupt_ids": [rows.approval.interrupt_id]}
        child.interrupt_id = rows.approval.interrupt_id
        await db.flush()
    await check_resumed_room_intent(db, child, rows.run, rows.assignment)
    if receipt == "approval":
        assert rows.approval is not None
        rows.approval.decided_by = None
        await db.flush()
        with pytest.raises(NotFoundError):
            await check_resumed_room_intent(db, child, rows.run, rows.assignment)
        rows.approval.decided_by = rows.actor.user_id
    command.input_payload = {}
    await db.flush()
    with pytest.raises(NotFoundError) as error:
        await check_resumed_room_intent(db, child, rows.run, rows.assignment)
    assert error.value.code == room_not_found().code
    child.status = "interrupted"
    child.is_active = False
    child.interrupt_id = "unrelated-next-pause"
    await db.flush()
    await check_resumed_room_intent(db, child, rows.run, rows.assignment)


async def test_resume_rejects_a_different_answered_slot_or_two_competing_receipts(
    db: AsyncSession,
) -> None:
    rows = await seed_unit_room_execution(db, waiting_approval=True)
    wait = await _question(db, rows)
    child, _ = await _respond(db, rows, wait)
    for submitted in ([rows.run.interrupt_id], [wait.interrupt_id, "another-slot"], []):
        child.metadata_json = {"resumed_interrupt_ids": submitted}
        await db.flush()
        with pytest.raises(NotFoundError):
            await check_resumed_room_intent(db, child, rows.run, rows.assignment)
    child.metadata_json = {"resumed_interrupt_ids": [wait.interrupt_id]}
    assert rows.approval is not None
    rows.approval.resumed_run_id = child.id
    rows.approval.decided_by = rows.actor.user_id
    rows.approval.status = "approved"
    rows.approval.decided_at = datetime.now(UTC)
    await db.flush()
    with pytest.raises(NotFoundError):
        await check_resumed_room_intent(db, child, rows.run, rows.assignment)
