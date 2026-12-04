"""A failed resume claim is rolled back before the scheduler settles its answered room wait."""

from dataclasses import dataclass
from unittest.mock import AsyncMock
from uuid import UUID

import pytest
from langgraph.checkpoint.memory import InMemorySaver
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.approvals import room_questions, room_waits
from app.approvals.inbox import InboxError
from app.authz.conversation_agent_checks import bind_request_authz
from app.authz.fake import FakeAuthz
from app.authz.service import AuthzService
from app.conversation_gate.policy import read_admission_policy
from app.conversation_runs import site
from app.database import tenant_session
from app.guardrails.pinning import ADMISSION_METADATA_KEY
from app.models.approval_request import ApprovalRequest
from app.models.conversation import Conversation
from app.models.conversation_run import ConversationRun
from app.models.conversation_run_input import ConversationRunInput
from app.models.room_work import RoomAssignment
from app.models.room_work_execution import RoomAssignmentRun, RoomExecutionBinding
from app.models.room_work_wait import RoomQuestionWait
from app.security.ag_ui_delivery_envelope import InvalidDelivery
from app.services.room_work import dispatch_room_assignment
from app.services.room_work_dispatch_denial import settle_queued_dispatch_denial
from tests.conftest import TestSession
from tests.rooms.room_execution_fixture import ExecutionRows, seed_unit_room_execution
from tests.rooms.test_room_wait_recording import (  # noqa: PLC2701
    APPROVAL,
    CONNECT,
    _interrupt,
    _record,
)


@dataclass(frozen=True)
class Answer:
    rows: ExecutionRows
    saver: InMemorySaver
    receipt_id: UUID
    sealed: str


async def _answer(db: AsyncSession, monkeypatch: pytest.MonkeyPatch, kind: str) -> Answer:
    await bind_request_authz(AuthzService(FakeAuthz(), mode="legacy"))
    saver = InMemorySaver()
    monkeypatch.setattr("app.agent_runtime.checkpointer.get_checkpointer", lambda: saver)
    monkeypatch.setattr(site, "runs_on_worker", AsyncMock(return_value=False))
    rows = await seed_unit_room_execution(db)
    policy = await read_admission_policy(db, rows.actor.tenant_id)
    rows.input.admission_policy_version = policy.version
    rows.input.admission_policy_snapshot = policy.to_snapshot()
    rows.input.admission_inspection_status = "not_required"
    rows.run.metadata_json = {ADMISSION_METADATA_KEY: policy.to_snapshot()}
    rows.conversation.runtime_policy_source = rows.run.runtime_policy_source = "stored"
    rows.request.run_count = 1
    await _interrupt(db, rows, saver, APPROVAL if kind == "approval" else CONNECT)
    assert await _record(db, rows) == kind
    rows.assignment.status, rows.assignment.wait_reason = "waiting", kind
    await db.commit()
    if kind == "approval":
        approval = (await db.scalars(select(ApprovalRequest))).one()
        await room_waits.decide_room_approval(
            db, approval, decisions=[{"type": "approve"}], actor=rows.actor
        )
        receipt_id, sealed = approval.id, approval.room_resume_encrypted
    else:
        question = (await db.scalars(select(RoomQuestionWait))).one()
        await room_questions.answer_room_connection(
            db, question.id, actor=rows.actor, action="cancel", attempt=1
        )
        receipt_id, sealed = question.id, question.answer_encrypted
    assert sealed
    await db.commit()
    return Answer(rows, saver, receipt_id, sealed)


async def _failed_dispatch(answer: Answer, error_type: type[Exception]) -> Exception:
    rows = answer.rows
    async with tenant_session(rows.actor, maker=TestSession) as worker:
        with pytest.raises(error_type) as caught:
            await dispatch_room_assignment(worker, rows.assignment.id)
        claim = await worker.get_one(RoomAssignment, rows.assignment.id)
        assert (claim.status, claim.wait_reason) == ("running", None)
        await worker.rollback()
    return caught.value


async def _original_attempt_only(db: AsyncSession, rows: ExecutionRows) -> None:
    assert list(await db.scalars(select(RoomExecutionBinding.id))) == [rows.binding.id]
    assert list(await db.scalars(select(Conversation.id))) == [rows.conversation.id]
    assert list(await db.scalars(select(ConversationRun.id))) == [rows.run.id]
    assert list(await db.scalars(select(RoomAssignmentRun.run_id))) == [rows.run.id]
    assert list(await db.scalars(select(ConversationRunInput.id))) == [rows.input.id]


@pytest.mark.parametrize("kind", ["approval", "connection"])
@pytest.mark.parametrize("damage", ["ciphertext", "checkpoint"])
async def test_unrecoverable_resume_retires_only_the_unconsumed_answer(
    room_share_sessions: None,
    db: AsyncSession,
    monkeypatch: pytest.MonkeyPatch,
    kind: str,
    damage: str,
) -> None:
    answer = await _answer(db, monkeypatch, kind)
    rows = answer.rows
    if damage == "ciphertext":
        if kind == "approval":
            approval = await db.get_one(ApprovalRequest, answer.receipt_id)
            approval.room_resume_encrypted = "corrupted-test-envelope"
        else:
            question = await db.get_one(RoomQuestionWait, answer.receipt_id)
            question.answer_encrypted = "corrupted-test-envelope"
        await db.commit()
    else:
        await answer.saver.adelete_thread(str(rows.conversation.id))

    error = await _failed_dispatch(
        answer, InvalidDelivery if damage == "ciphertext" else InboxError
    )
    async with tenant_session(rows.actor, maker=TestSession) as recovery:
        queued = await recovery.get_one(RoomAssignment, rows.assignment.id)
        assert (queued.status, queued.wait_reason) == ("queued", "turn")
        assert await settle_queued_dispatch_denial(recovery, rows.actor, queued.id, error)
        await recovery.commit()

    async with tenant_session(rows.actor, maker=TestSession) as readback:
        stopped = await readback.get_one(RoomAssignment, rows.assignment.id)
        assert (stopped.status, stopped.wait_reason) == ("rejected", None)
        if kind == "approval":
            approval = await readback.get_one(ApprovalRequest, answer.receipt_id)
            assert (approval.status, approval.room_resume_encrypted, approval.resumed_run_id) == (
                "approved",
                None,
                None,
            )
        else:
            question = await readback.get_one(RoomQuestionWait, answer.receipt_id)
            assert (question.status, question.answer_encrypted, question.resumed_run_id) == (
                "canceled",
                None,
                None,
            )
        await _original_attempt_only(readback, rows)


@pytest.mark.parametrize("condition", ["checkpoint_outage", "repaired_after_rollback"])
async def test_recoverable_answer_can_still_resume_on_the_next_dispatch(
    room_share_sessions: None, db: AsyncSession, monkeypatch: pytest.MonkeyPatch, condition: str
) -> None:
    answer = await _answer(db, monkeypatch, "connection")
    rows = answer.rows
    if condition == "checkpoint_outage":
        with monkeypatch.context() as outage:
            outage.setattr(answer.saver, "aget_tuple", AsyncMock(side_effect=OSError("offline")))
            error = await _failed_dispatch(answer, OSError)
    else:
        wait = await db.get_one(RoomQuestionWait, answer.receipt_id)
        wait.answer_encrypted = "corrupted-test-envelope"
        await db.commit()
        error = await _failed_dispatch(answer, InvalidDelivery)
        wait.answer_encrypted = answer.sealed
        await db.commit()

    async with tenant_session(rows.actor, maker=TestSession) as recovery:
        assert not await settle_queued_dispatch_denial(
            recovery, rows.actor, rows.assignment.id, error
        )
        await recovery.commit()
        await _original_attempt_only(recovery, rows)
        wait = await recovery.get_one(RoomQuestionWait, answer.receipt_id)
        assert (wait.status, wait.answer_encrypted, wait.resumed_run_id) == (
            "answered",
            answer.sealed,
            None,
        )
        await recovery.commit()

    async with tenant_session(rows.actor, maker=TestSession) as worker:
        await dispatch_room_assignment(worker, rows.assignment.id)
        await worker.commit()
        child = (
            await worker.scalars(select(ConversationRun).where(ConversationRun.source == "resume"))
        ).one()
        wait = await worker.get_one(RoomQuestionWait, answer.receipt_id)
        assert (child.parent_run_id, wait.status, wait.resumed_run_id, wait.answer_encrypted) == (
            rows.run.id,
            "resumed",
            child.id,
            None,
        )
