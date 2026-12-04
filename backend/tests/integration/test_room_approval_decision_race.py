"""Concurrent Room decisions persist exactly one continuation per physical attempt."""

import asyncio
from datetime import timedelta

import pytest
from langgraph.checkpoint.memory import InMemorySaver
from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from app.approvals import service
from app.approvals.inbox import InboxError
from app.approvals.room_waits import decide_room_approval, load_room_resume
from app.authz.conversation_agent_checks import bind_request_authz
from app.authz.fake import FakeAuthz
from app.authz.service import AuthzService
from app.database import tenant_session
from app.models.approval_request import ApprovalRequest
from app.models.audit_event import AuditEvent
from app.models.conversation_run import ConversationRun
from app.models.room_work import RoomAssignment
from app.models.room_work_execution import RoomAssignmentRun
from app.security.cipher import blob_version
from app.services.room_work_queue import claim_room_assignment_slot, ready_room_assignment_ids
from tests.authz.i06_rls_lab import RlsLab, async_url
from tests.authz.test_ag_ui_command_receipt_integration import lab as lab
from tests.authz.test_ag_ui_command_receipt_integration import sessions as sessions
from tests.integration.test_room_grant_period_concurrency import commit_after_lock_wait
from tests.rooms.room_execution_fixture import (
    ExecutionRows,
    seed_room_task,
    seed_unit_room_execution,
)
from tests.test_ag_ui_pending_checkpoint import PausedChat, ask


async def _seed(
    lab: RlsLab, monkeypatch: pytest.MonkeyPatch, *, two_requests: bool = False
) -> list[ExecutionRows]:
    await bind_request_authz(AuthzService(FakeAuthz(), mode="legacy"))
    saver = InMemorySaver()
    monkeypatch.setattr("app.agent_runtime.checkpointer.get_checkpointer", lambda: saver)
    admin = create_async_engine(async_url(lab.admin_url))
    try:
        async with AsyncSession(admin, expire_on_commit=False) as db:
            first = await seed_unit_room_execution(db, waiting_approval=True)
            requests = [first]
            if two_requests:
                requests.append(
                    await seed_room_task(
                        db,
                        actor=first.actor,
                        agent=first.agent,
                        room=first.room,
                        period=first.period,
                        roster=first.roster,
                        waiting_approval=True,
                    )
                )
            for rows in requests:
                assert rows.approval is not None
                payload = {
                    "action_requests": [{"name": "review", "args": {"task": str(rows.task.id)}}],
                    "review_configs": [
                        {"action_name": "review", "allowed_decisions": ["approve", "reject"]}
                    ],
                }
                chat = PausedChat(db, rows.run, rows.conversation, rows.actor, saver)
                result = await chat.graph(review=ask(payload)).ainvoke(
                    {"answers": []}, chat.config()
                )
                [interrupt] = result["__interrupt__"]
                rows.run.interrupt_id = rows.approval.interrupt_id = interrupt.id
                rows.run.metadata_json = {"room_interrupts": {interrupt.id: True}}
                rows.approval.args_digest = service.args_digest(payload)
                rows.approval.actions = service.room_action_display(payload)
            await db.commit()
            return requests
    finally:
        await admin.dispose()


async def _decide(
    db: AsyncSession, rows: ExecutionRows, kind: str, *, expiry: bool = False
) -> None:
    assert rows.approval is not None
    row = await db.get_one(ApprovalRequest, rows.approval.id)
    await decide_room_approval(db, row, decisions=[{"type": kind}], actor=rows.actor, expiry=expiry)


async def _queued(db: AsyncSession, rows: ExecutionRows, status: str, kind: str) -> str:
    assert rows.approval is not None
    decision = await db.get_one(ApprovalRequest, rows.approval.id)
    assert (decision.status, decision.decisions, decision.decision_no) == (status, [kind], 1)
    assert (decision.run_id, decision.room_assignment_id, decision.interrupt_id) == (
        rows.run.id,
        rows.assignment.id,
        rows.run.interrupt_id,
    )
    assert decision.channel == ("expiry" if status == "expired" else "inbox")
    assert decision.decided_by == (None if status == "expired" else rows.actor.user_id)
    assert decision.decided_at is not None and decision.resumed_run_id is None
    audit = select(AuditEvent.action).where(
        AuditEvent.target_type == "approval_request",
        AuditEvent.target_id == str(decision.id),
        AuditEvent.action.in_(("approval.expired", "approval.decided")),
    )
    assert list(await db.scalars(audit)) == [
        "approval.expired" if status == "expired" else "approval.decided"
    ]
    assert decision.room_resume_encrypted
    assert blob_version(decision.room_resume_encrypted) in (1, 2)
    assignment = await db.get_one(RoomAssignment, rows.assignment.id)
    assert (assignment.status, assignment.wait_reason, assignment.queue_priority) == (
        "queued",
        "turn",
        1,
    )
    assert (assignment.request_id, assignment.task_id, assignment.binding_id) == (
        rows.request.id,
        rows.task.id,
        rows.binding.id,
    )
    assert list(
        await db.scalars(
            select(ConversationRun.id).where(
                ConversationRun.conversation_id == rows.conversation.id
            )
        )
    ) == [rows.run.id]
    assert list(
        await db.scalars(
            select(RoomAssignmentRun.run_id).where(RoomAssignmentRun.assignment_id == assignment.id)
        )
    ) == [rows.run.id]
    return decision.room_resume_encrypted


async def _read_slot(db: AsyncSession, rows: ExecutionRows, kind: str) -> None:
    assert await claim_room_assignment_slot(db, rows.assignment.id, context=rows.actor)
    sealed = await load_room_resume(db, rows.assignment.id)
    assert sealed is not None and rows.approval is not None
    decision, params = sealed
    assert params.responses is not None
    [entry] = params.responses
    assert decision.id == rows.approval.id
    assert (entry.interrupt_id, entry.namespace, entry.response) == (
        rows.run.interrupt_id,
        rows.approval.namespace,
        {"decisions": [{"type": kind}]},
    )


@pytest.mark.parametrize(
    ("expiry_first", "expiry_second"),
    [(False, True), (True, False), (False, False)],
    ids=["decision-first", "expiry-first", "two-user-decisions"],
)
async def test_decision_and_expiry_record_one_continuation(
    lab: RlsLab,
    sessions: async_sessionmaker[AsyncSession],
    monkeypatch: pytest.MonkeyPatch,
    expiry_first: bool,
    expiry_second: bool,
) -> None:
    [rows] = await _seed(lab, monkeypatch)
    assert rows.approval is not None
    deadline = rows.approval.expires_at
    before = deadline - timedelta(seconds=1)
    after = deadline + timedelta(seconds=1)
    async with (
        tenant_session(rows.actor, maker=sessions) as holder,
        tenant_session(rows.actor, maker=sessions) as contender,
    ):
        # Both callers see the same pending card. The winner keeps its change uncommitted.
        stale = await contender.get_one(ApprovalRequest, rows.approval.id)
        assert stale.status == "pending"
        monkeypatch.setattr(service, "now", lambda: after if expiry_first else before)
        await _decide(holder, rows, "reject" if expiry_first else "approve", expiry=expiry_first)
        monkeypatch.setattr(
            service, "now", lambda: after if expiry_first or expiry_second else before
        )
        pid = await contender.scalar(text("SELECT pg_backend_pid()"))
        assert isinstance(pid, int)
        competing = asyncio.create_task(
            _decide(contender, rows, "approve" if expiry_first else "reject", expiry=expiry_second)
        )
        with pytest.raises(InboxError) as failure:
            await commit_after_lock_wait(holder, pid, competing)
        assert (failure.value.status, failure.value.code) == (409, "approval_stale")
    async with tenant_session(rows.actor, maker=sessions) as verify:
        kind = "reject" if expiry_first else "approve"
        await _queued(verify, rows, "expired" if expiry_first else "approved", kind)
        await _read_slot(verify, rows, kind)


async def test_independent_decisions_queue_their_own_attempts(
    lab: RlsLab, sessions: async_sessionmaker[AsyncSession], monkeypatch: pytest.MonkeyPatch
) -> None:
    first, second = await _seed(lab, monkeypatch, two_requests=True)
    assert (first.room.id, first.agent.id) == (second.room.id, second.agent.id)
    assert first.task.id != second.task.id and first.conversation.id != second.conversation.id
    async with (
        tenant_session(first.actor, maker=sessions) as holder,
        tenant_session(second.actor, maker=sessions) as contender,
    ):
        await _decide(holder, first, "approve")
        pid = await contender.scalar(text("SELECT pg_backend_pid()"))
        assert isinstance(pid, int)
        competing = asyncio.create_task(_decide(contender, second, "reject"))
        await commit_after_lock_wait(holder, pid, competing)
        await contender.commit()
    async with tenant_session(first.actor, maker=sessions) as verify:
        approved = await _queued(verify, first, "approved", "approve")
        rejected = await _queued(verify, second, "rejected", "reject")
        assert approved != rejected
        heads = ready_room_assignment_ids().where(RoomAssignment.room_id == first.room.id)
        assert list(await verify.scalars(heads)) == [first.assignment.id]
        assert not await claim_room_assignment_slot(
            verify, second.assignment.id, context=second.actor
        )
        await _read_slot(verify, first, "approve")
        assert list(await verify.scalars(heads)) == []
        completed = await verify.get_one(RoomAssignment, first.assignment.id)
        completed.status = "completed"
        await verify.commit()
    async with tenant_session(second.actor, maker=sessions) as next_turn:
        await _read_slot(next_turn, second, "reject")
