"""A room connection decision and an unanswered wait belong to one physical interruption."""

from dataclasses import replace
from datetime import UTC, datetime, timedelta
from typing import Literal, cast
from unittest.mock import AsyncMock
from uuid import UUID, uuid4

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.approvals import room_questions, service
from app.approvals.inbox import InboxError
from app.authz.conversation_agent_checks import bind_request_authz
from app.authz.fake import FakeAuthz
from app.authz.service import AuthzService
from app.database import bind_tenant
from app.exceptions import AppError
from app.feature_settings import PROJECTS_ROOMS, with_feature
from app.models.conversation_run import ConversationRun
from app.models.conversation_run_input import ConversationRunInput
from app.models.organization import Tenant
from app.models.room_work import RoomAssignment
from app.models.room_work_execution import RoomAssignmentRun
from app.models.room_work_wait import RoomQuestionWait
from tests.authz.d04_support import OTHER_USER_ID
from tests.authz.unit_scope_fixture import unit_context
from tests.conftest import TEST_USER_ID, TestSession
from tests.integration.room_work_graph import insert_work_graph
from tests.rooms.room_execution_fixture import (
    ExecutionRows,
    next_room_attempt,
    seed_unit_room_execution,
)

Reason = Literal["question", "connection"]
Action = Literal["retry", "skip", "cancel"]


@pytest.fixture
async def rows(db: AsyncSession) -> ExecutionRows:
    await bind_tenant(db, unit_context(TEST_USER_ID))
    await bind_request_authz(AuthzService(FakeAuthz(), mode="legacy"))
    return await seed_unit_room_execution(db)


async def _wait(
    db: AsyncSession, rows: ExecutionRows, kind: Reason = "connection"
) -> RoomQuestionWait:
    rows.run.status, rows.run.is_active, rows.run.interrupt_id = "interrupted", False, "slot-1"
    rows.assignment.status, rows.assignment.wait_reason = "waiting", kind
    wait = RoomQuestionWait(
        room_id=rows.room.id,
        org_id=rows.actor.org_id,
        tenant_id=rows.actor.tenant_id,
        target_user_id=rows.actor.user_id,
        request_id=rows.request.id,
        task_id=rows.task.id,
        assignment_id=rows.assignment.id,
        conversation_id=rows.conversation.id,
        run_id=rows.run.id,
        interrupt_id=rows.run.interrupt_id,
        kind=kind,
        expires_at=datetime.now(UTC) + timedelta(hours=1),
    )
    db.add(wait)
    await db.commit()
    return wait


def _pending(attempt: int) -> service.PendingInterrupt:
    return service.PendingInterrupt(
        "slot-1", {"type": "auth_required", "attempt": attempt}, ("connection-node",)
    )


@pytest.fixture
def checkpoint(monkeypatch: pytest.MonkeyPatch) -> AsyncMock:
    live = AsyncMock(return_value=[_pending(2)])
    monkeypatch.setattr("app.approvals.room_recording.room_checkpoint_interrupts", live)
    return live


async def _physical_resume(db: AsyncSession, rows: ExecutionRows, wait: RoomQuestionWait) -> UUID:
    resumed = ConversationRun(
        tenant_id=rows.actor.tenant_id,
        org_id=rows.actor.org_id,
        user_id=rows.actor.user_id,
        conversation_id=rows.conversation.id,
        agent_id=rows.agent.id,
        parent_run_id=wait.run_id,
        interrupt_id=wait.interrupt_id,
        metadata_json={"resumed_interrupt_ids": [wait.interrupt_id]},
        source="resume",
        run_source="CHAT",
        status="queued",
        is_active=True,
    )
    db.add(resumed)
    await db.flush()
    queued = ConversationRunInput(
        conversation_id=rows.conversation.id,
        agent_id=rows.agent.id,
        user_id=rows.actor.user_id,
        run_id=resumed.id,
        client_request_id=str(uuid4()),
        source="resume",
        position=2,
        input_payload={},
        status="claimed",
    )
    db.add(queued)
    await db.flush()
    db.add(
        RoomAssignmentRun(
            room_id=rows.room.id,
            org_id=rows.actor.org_id,
            tenant_id=rows.actor.tenant_id,
            request_id=rows.request.id,
            task_id=rows.task.id,
            assignment_id=rows.assignment.id,
            binding_id=rows.binding.id,
            conversation_id=rows.conversation.id,
            run_id=resumed.id,
            input_id=queued.id,
            parent_run_id=rows.run.id,
            request_run_number=2,
        )
    )
    await db.flush()
    return resumed.id


@pytest.mark.parametrize("action", ["retry", "skip", "cancel"])
async def test_answer_bound_to_exact_connection_and_one_physical_resume(
    db: AsyncSession, rows: ExecutionRows, checkpoint: AsyncMock, action: Action
) -> None:
    wait = await _wait(db, rows)
    await room_questions.answer_room_connection(
        db, wait.id, actor=rows.actor, action=action, attempt=2
    )
    await db.commit()
    assert wait.status == "answered" and wait.answer_encrypted and wait.resumed_run_id is None
    assert (
        rows.assignment.status,
        rows.assignment.wait_reason,
        rows.assignment.queue_priority,
    ) == ("queued", "turn", 1)
    assert list(await db.scalars(select(ConversationRun.id))) == [rows.run.id]
    rows.assignment.status, rows.assignment.wait_reason = "running", None
    await db.commit()
    assert await room_questions.load_room_answer(db, rows.assignment.id, wait_id=uuid4()) is None
    answer = await room_questions.load_room_answer(db, rows.assignment.id, wait_id=wait.id)
    assert answer is not None
    saved, params = answer
    assert saved.id == wait.id and params.responses is not None
    [entry] = params.responses
    assert entry.interrupt_id == wait.interrupt_id
    assert entry.namespace == ["connection-node"]
    assert entry.response == {"decisions": [{"type": "respond", "message": action, "attempt": 2}]}
    assert checkpoint.await_count >= 2
    with pytest.raises((AppError, InboxError)):
        await room_questions.link_room_answer(db, wait.id, uuid4())
    resumed = await _physical_resume(db, rows, wait)
    await room_questions.link_room_answer(db, wait.id, resumed)
    await room_questions.link_room_answer(db, wait.id, resumed)
    assert (wait.status, wait.resumed_run_id, wait.answer_encrypted) == ("resumed", resumed, None)
    assert await room_questions.load_room_answer(db, rows.assignment.id) is None


@pytest.mark.parametrize(
    "condition", ["wrong_user", "old_attempt", "free_text", "ask_user", "elapsed"]
)
async def test_unadmitted_connection_response_leaves_no_answer_or_queue_entry(
    db: AsyncSession, rows: ExecutionRows, checkpoint: AsyncMock, condition: str
) -> None:
    wait = await _wait(db, rows, "question" if condition == "ask_user" else "connection")
    actor = rows.actor if condition != "wrong_user" else replace(rows.actor, user_id=OTHER_USER_ID)
    if condition == "elapsed":
        wait.expires_at = datetime.now(UTC) - timedelta(seconds=1)
        await db.commit()
    action = cast(Action, "uninspected human text") if condition == "free_text" else "retry"
    with pytest.raises((AppError, InboxError)) as denied:
        await room_questions.answer_room_connection(
            db, wait.id, actor=actor, action=action, attempt=1 if condition == "old_attempt" else 2
        )
    if condition == "wrong_user":
        assert denied.value.status == 404
    await db.refresh(wait, ["status", "answer_encrypted"])
    assert wait.status == "pending" and wait.answer_encrypted is None
    assert rows.assignment.status == "waiting" and rows.assignment.queue_priority == 0


async def test_answer_crossing_deadline_during_checkpoint_read_stays_pending(
    db: AsyncSession, rows: ExecutionRows, checkpoint: AsyncMock, monkeypatch: pytest.MonkeyPatch
) -> None:
    wait = await _wait(db, rows)
    deadline = service.aware(wait.expires_at)
    clock = deadline - timedelta(seconds=1)
    monkeypatch.setattr(service, "now", lambda: clock)

    async def read_after_deadline(*_args: object) -> list[service.PendingInterrupt]:
        nonlocal clock
        clock = deadline + timedelta(seconds=1)
        return [_pending(2)]

    checkpoint.side_effect = read_after_deadline
    with pytest.raises(InboxError) as stale:
        await room_questions.answer_room_connection(
            db, wait.id, actor=rows.actor, action="retry", attempt=2
        )
    assert stale.value.status == 409
    checkpoint.assert_awaited_once()
    await db.commit()
    await db.refresh(wait, ["status", "answer_encrypted", "decided_at", "resumed_run_id"])
    assert (wait.status, wait.answer_encrypted, wait.decided_at, wait.resumed_run_id) == (
        "pending",
        None,
        None,
        None,
    )
    await db.refresh(rows.assignment, ["status", "wait_reason", "queue_priority"])
    assert (
        rows.assignment.status,
        rows.assignment.wait_reason,
        rows.assignment.queue_priority,
    ) == ("waiting", "connection", 0)


async def test_new_checkpoint_attempt_invalidates_queued_answer(
    db: AsyncSession, rows: ExecutionRows, checkpoint: AsyncMock
) -> None:
    wait = await _wait(db, rows)
    await room_questions.answer_room_connection(
        db, wait.id, actor=rows.actor, action="skip", attempt=2
    )
    await db.commit()
    rows.assignment.status, rows.assignment.wait_reason = "running", None
    await db.commit()
    checkpoint.return_value = [_pending(3)]
    with pytest.raises((AppError, InboxError)) as stale:
        await room_questions.load_room_answer(db, rows.assignment.id)
    assert stale.value.status == 409
    assert wait.resumed_run_id is None
    assert list(await db.scalars(select(ConversationRun.id))) == [rows.run.id]


async def test_question_option_is_bound_to_original_order_and_rejects_other_input(
    db: AsyncSession,
    rows: ExecutionRows,
    checkpoint: AsyncMock,
) -> None:
    wait = await _wait(db, rows, "question")
    choices = [
        {"id": "first", "label": "First"},
        {"id": "second", "label": "Second", "disabled": True},
    ]
    payload = {"type": "ask_user", "mode": "option_list", "maxSelections": 1, "options": choices}

    def set_checkpoint() -> None:
        checkpoint.return_value = [service.PendingInterrupt("slot-1", payload, ("tool",))]

    set_checkpoint()
    for invalid in (True, "first", 1, 2):
        with pytest.raises(InboxError, match="invalid_room_answer"):
            await room_questions.select_room_question_option(
                db, wait.id, actor=rows.actor, option_index=cast(int, invalid)
            )
    await db.refresh(wait, ["status", "answer_encrypted"])
    assert wait.status == "pending" and wait.answer_encrypted is None
    await room_questions.select_room_question_option(db, wait.id, actor=rows.actor, option_index=0)
    rows.assignment.status, rows.assignment.wait_reason = "running", None
    await db.commit()
    choices.reverse()
    set_checkpoint()
    with pytest.raises(InboxError, match="room_answer_stale"):
        await room_questions.load_room_answer(db, rows.assignment.id)
    assert wait.resumed_run_id is None
    assert list(await db.scalars(select(ConversationRun.id))) == [rows.run.id]


async def test_feature_closure_holds_answer_until_room_reopens(
    db: AsyncSession, rows: ExecutionRows, checkpoint: AsyncMock
) -> None:
    from app.services.room_work_lifecycle import reconcile_room_assignment_lifecycle

    wait = await _wait(db, rows)
    company = await db.get(Tenant, rows.actor.tenant_id)
    assert company is not None
    company.settings = with_feature(company.settings, PROJECTS_ROOMS, False)
    await db.commit()
    await room_questions.answer_room_connection(
        db, wait.id, actor=rows.actor, action="retry", attempt=2
    )
    await db.commit()
    assert (rows.assignment.status, rows.assignment.wait_reason, rows.assignment.hold_reason) == (
        "waiting",
        "held",
        "connection",
    )
    assert wait.status == "answered" and wait.resumed_run_id is None
    assert not await room_questions.expire_one_question(
        db, wait.id, now=datetime.now(UTC) + timedelta(days=2)
    )
    company.settings = with_feature(company.settings, PROJECTS_ROOMS, True)
    await db.commit()
    await reconcile_room_assignment_lifecycle(
        db, rows.assignment.id, authz=AuthzService(FakeAuthz(), mode="legacy")
    )
    await db.refresh(rows.assignment)
    assert (
        rows.assignment.status,
        rows.assignment.wait_reason,
        rows.assignment.queue_priority,
    ) == ("queued", "turn", 1)


@pytest.mark.parametrize("kind", ["question", "connection"])
async def test_expiry_fails_only_own_current_wait_without_starting_a_run(
    db: AsyncSession, rows: ExecutionRows, kind: Reason
) -> None:
    wait = await _wait(db, rows, kind)
    shared = {
        "tenants": rows.actor.tenant_id,
        "organizations": rows.actor.org_id,
        "users": rows.actor.user_id,
        "agents": rows.agent.id,
        "rooms": rows.room.id,
        "room_member_periods": rows.period.id,
        "room_messages": rows.request.message_id,
        "room_requests": rows.request.id,
    }
    sibling = await db.run_sync(
        lambda session: insert_work_graph(
            session.connection(), rows.actor.tenant_id, same_request=shared
        )
    )
    other = await db.get_one(RoomQuestionWait, sibling["room_question_waits"])
    other_assignment = await db.get_one(RoomAssignment, other.assignment_id)
    assert other.request_id == wait.request_id and other.task_id != wait.task_id
    now = datetime.now(UTC)
    assert not await room_questions.expire_one_question(db, wait.id, now=now)
    assert await room_questions.expire_one_question(db, wait.id, now=now + timedelta(days=1))
    assert not await room_questions.expire_one_question(db, wait.id, now=now + timedelta(days=1))
    for row in (wait, rows.assignment, other, other_assignment):
        await db.refresh(row)
    assert wait.status == "expired" and wait.resumed_run_id is None
    assert rows.assignment.status == "failed" and rows.assignment.wait_reason is None
    assert other.status == "pending" and other_assignment.status == "waiting"
    assert set(await db.scalars(select(ConversationRun.id))) == {rows.run.id, other.run_id}


async def test_expired_wait_never_fails_newer_attempt_on_original_hidden_conversation(
    db: AsyncSession, rows: ExecutionRows
) -> None:
    old = await _wait(db, rows)
    next_rows = await next_room_attempt(db, rows)
    current = await _wait(db, next_rows)
    assert (
        old.conversation_id == current.conversation_id and old.interrupt_id == current.interrupt_id
    )
    assert await room_questions.expire_one_question(
        db, old.id, now=datetime.now(UTC) + timedelta(days=1)
    )
    await db.refresh(current)
    await db.refresh(next_rows.assignment)
    assert current.status == "pending" and next_rows.assignment.status == "waiting"
    assert next_rows.assignment.wait_reason == "connection"
    assert set(await db.scalars(select(ConversationRun.id))) == {rows.run.id, next_rows.run.id}


async def test_late_expiry_of_prior_physical_run_cannot_fail_current_run_of_same_attempt(
    db: AsyncSession, rows: ExecutionRows
) -> None:
    old = await _wait(db, rows)
    child = await _physical_resume(db, rows, old)
    run = await db.get(ConversationRun, child)
    assert run is not None
    current = await _wait(db, replace(rows, run=run))
    assert old.assignment_id == current.assignment_id and old.run_id != current.run_id
    assert await room_questions.expire_one_question(
        db, old.id, now=datetime.now(UTC) + timedelta(days=1)
    )
    await db.refresh(current)
    await db.refresh(rows.assignment)
    assert (rows.assignment.status, rows.assignment.wait_reason) == ("waiting", "connection")
    assert current.status == "pending" and current.resumed_run_id is None


async def test_sweep_retires_committed_due_wait_once(
    db: AsyncSession, rows: ExecutionRows, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("app.database.async_session", TestSession)
    wait = await _wait(db, rows, "question")
    assert await room_questions.expire_due_questions() == 0
    wait.expires_at = datetime.now(UTC) - timedelta(seconds=1)
    await db.commit()
    assert await room_questions.expire_due_questions() == 1
    assert await room_questions.expire_due_questions() == 0
    await db.refresh(wait)
    assert wait.status == "expired" and wait.resumed_run_id is None
    assert list(await db.scalars(select(ConversationRun.id))) == [rows.run.id]
