"""Persist room waits only for a currently authorized physical run and its live graph write."""

from datetime import UTC, datetime
from typing import Any
from unittest.mock import Mock
from uuid import UUID, uuid4

import pytest
from langchain_core.runnables import RunnableConfig
from langgraph.checkpoint.memory import InMemorySaver
from langgraph.types import Command
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.approvals import recording, service
from app.approvals.room_recording import record_room_wait
from app.authz.conversation_agent_checks import bind_request_authz
from app.authz.fake import FakeAuthz
from app.authz.org_context import OrgContext
from app.authz.organization_execution_gateway import acquire_execution_proof
from app.authz.room_execution_scope import room_context_for_run
from app.authz.service import AuthzService
from app.models.approval_request import ApprovalRequest
from app.models.conversation_run import ConversationRun
from app.models.room_assignment_status import RoomAssignmentStatusOutbox
from app.models.room_work_wait import RoomQuestionWait
from app.tenancy.checkpoint_audit import run_configurable
from tests.authz.d04_support import OTHER_USER_ID
from tests.authz.g03_support import seed_conversation
from tests.rooms.room_execution_fixture import (
    ExecutionRows,
    next_room_attempt,
    seed_unit_room_execution,
)
from tests.rooms.test_room_execution_scope import enforced, grant_agent_to_requester
from tests.test_ag_ui_pending_checkpoint import PausedChat, ask, question
from tests.test_approval_requests import _interrupted_run

PRIVATE = "room-checkpoint-private-example"
APPROVAL: dict[str, Any] = {
    "action_requests": [
        {"name": f"tool-{PRIVATE}", "args": {"target": PRIVATE}, "description": PRIVATE}
    ],
    "review_configs": [
        {"action_name": f"tool-{PRIVATE}", "allowed_decisions": ["approve", "edit", "reject"]}
    ],
}
CONNECT: dict[str, Any] = {
    "type": "auth_required",
    "reason": "expired",
    "attempt": 1,
    "items": [{"resource_name": PRIVATE}],
}


@pytest.fixture
async def saver(monkeypatch: pytest.MonkeyPatch) -> InMemorySaver:
    await bind_request_authz(AuthzService(FakeAuthz(), mode="legacy"))
    memory = InMemorySaver()
    monkeypatch.setattr("app.agent_runtime.checkpointer.get_checkpointer", lambda: memory)
    return memory


async def _interrupt(
    db: AsyncSession,
    rows: ExecutionRows,
    saver: InMemorySaver,
    payload: dict[str, Any],
    *,
    producer: UUID | None = None,
    tenant: UUID | None = None,
    consume: bool = False,
    legacy: bool = False,
) -> str:
    graph = PausedChat(db, rows.run, rows.conversation, rows.actor, saver).graph(wait=ask(payload))
    config: RunnableConfig = {
        "configurable": {"thread_id": str(rows.conversation.id)}
        if legacy
        else run_configurable(
            str(rows.conversation.id), producer or rows.run.id, tenant or rows.actor.tenant_id
        )
    }
    output = await graph.ainvoke({"answers": []}, config)
    [interrupt] = output["__interrupt__"]
    if consume:
        await graph.ainvoke(Command(resume={interrupt.id: "answered"}), config)
    rows.run.interrupt_id = interrupt.id
    rows.run.status = "interrupted"
    rows.run.is_active = False
    await db.commit()
    return interrupt.id


async def _record(db: AsyncSession, rows: ExecutionRows) -> str | None:
    ctx = await room_context_for_run(db, rows.run.id, actor=rows.actor)
    await acquire_execution_proof(db, ctx)
    return await record_room_wait(db, rows.run, ctx)


async def _empty_waits(db: AsyncSession) -> None:
    assert await db.scalar(select(RoomQuestionWait.id)) is None
    assert await db.scalar(select(ApprovalRequest.id)) is None


async def _recorded_ids(db: AsyncSession, rows: ExecutionRows) -> object:
    metadata = await db.scalar(
        select(ConversationRun.metadata_json).where(ConversationRun.id == rows.run.id)
    )
    return (metadata or {}).get("room_interrupts")


async def test_room_approval_is_bound_and_opaque_after_redelivery(
    db: AsyncSession, saver: InMemorySaver
) -> None:
    rows = await seed_unit_room_execution(db)
    ident = await _interrupt(db, rows, saver, APPROVAL)
    assert await _record(db, rows) == "approval"
    assert await _recorded_ids(db, rows) == {ident: True}
    rows.assignment.status = "waiting"
    rows.assignment.wait_reason = "approval"
    await db.commit()

    assert await recording.record_interrupted_run(rows.run.id, rows.actor) == []
    [row] = list(await db.scalars(select(ApprovalRequest)))
    assert (
        row.source,
        row.room_assignment_id,
        row.conversation_id,
        row.run_id,
        row.interrupt_id,
    ) == ("room", rows.assignment.id, rows.conversation.id, rows.run.id, ident)
    assert row.subject_user_id == row.requester_user_id == row.decider_user_id == rows.actor.user_id
    assert row.status == "pending" and row.args_digest == service.args_digest(APPROVAL)
    [action] = row.actions
    assert set(action["allowed_decisions"]) == {"approve", "reject"}
    assert PRIVATE not in str((row.actions, row.namespace, row.agent_name))
    assert await db.scalar(select(RoomQuestionWait.id)) is None


async def test_worker_recorder_can_recover_an_unrecorded_approval(
    db: AsyncSession, saver: InMemorySaver
) -> None:
    rows = await seed_unit_room_execution(db)
    ident = await _interrupt(db, rows, saver, APPROVAL)
    rows.assignment.status = "waiting"
    rows.assignment.wait_reason = "approval"
    await db.commit()
    [recovered] = await recording.record_interrupted_run(rows.run.id, rows.actor)
    assert (recovered.source, recovered.interrupt_id, recovered.room_assignment_id) == (
        "room",
        ident,
        rows.assignment.id,
    )
    assert await recording.record_interrupted_run(rows.run.id, rows.actor) == []


@pytest.mark.parametrize("mode", ["fixed", "per_user"])
async def test_shared_agent_approval_belongs_to_original_room_requester(
    db: AsyncSession, saver: InMemorySaver, mode: str
) -> None:
    rows = await seed_unit_room_execution(db, agent_owner_id=OTHER_USER_ID, identity_mode=mode)
    await grant_agent_to_requester(db, rows)
    await bind_request_authz(enforced(rows))
    ident = await _interrupt(db, rows, saver, APPROVAL)
    assert await _record(db, rows) == "approval"
    [approval] = list(await db.scalars(select(ApprovalRequest)))
    assert approval.run_id == rows.run.id and approval.interrupt_id == ident
    assert approval.room_assignment_id == rows.assignment.id
    assert (
        approval.subject_user_id,
        approval.requester_user_id,
        approval.decider_user_id,
    ) == (rows.actor.user_id,) * 3
    assert rows.actor.user_id != OTHER_USER_ID
    assert rows.run.resource_owner_user_id == OTHER_USER_ID
    expected_subject = OTHER_USER_ID if mode == "fixed" else rows.actor.user_id
    assert rows.run.credential_subject_user_id == expected_subject


@pytest.mark.parametrize(
    ("payload", "kind"), [(question(PRIVATE), "question"), (CONNECT, "connection")]
)
async def test_native_wait_has_only_requester_and_exact_run_coordinates(
    db: AsyncSession, saver: InMemorySaver, payload: dict[str, Any], kind: str
) -> None:
    rows = await seed_unit_room_execution(db)
    ident = await _interrupt(db, rows, saver, payload)
    assert await _record(db, rows) == kind
    assert await _recorded_ids(db, rows) == {ident: True}
    rows.assignment.status = "waiting"
    rows.assignment.wait_reason = kind
    await db.commit()
    assert await recording.record_interrupted_run(rows.run.id, rows.actor) == []
    [wait] = list(await db.scalars(select(RoomQuestionWait)))
    assert (
        wait.kind,
        wait.status,
        wait.assignment_id,
        wait.room_id,
        wait.task_id,
        wait.request_id,
        wait.run_id,
        wait.conversation_id,
        wait.interrupt_id,
        wait.target_user_id,
    ) == (
        kind,
        "pending",
        rows.assignment.id,
        rows.room.id,
        rows.task.id,
        rows.request.id,
        rows.run.id,
        rows.conversation.id,
        ident,
        rows.actor.user_id,
    )
    assert wait.answer_encrypted is None and wait.resumed_run_id is None
    assert service.aware(wait.expires_at) > service.now()
    assert PRIVATE not in str(vars(wait))
    assert await db.scalar(select(ApprovalRequest.id)) is None


async def test_parallel_pending_ids_are_snapshotted_without_contents(
    db: AsyncSession, saver: InMemorySaver
) -> None:
    rows = await seed_unit_room_execution(db)
    chat = PausedChat(db, rows.run, rows.conversation, rows.actor, saver)
    graph = chat.graph(tool=ask(APPROVAL), form=ask(question(PRIVATE)))
    result = await graph.ainvoke({"answers": []}, chat.config())
    by_type = {slot.value.get("type", "approval"): slot.id for slot in result["__interrupt__"]}
    assert set(by_type) == {"approval", "ask_user"}
    rows.run.interrupt_id = by_type["approval"]
    rows.run.status, rows.run.is_active = "interrupted", False
    await db.commit()

    assert await _record(db, rows) == "approval"
    assert await _recorded_ids(db, rows) == {
        by_type["approval"]: True,
        by_type["ask_user"]: True,
    }
    assert (await db.scalars(select(ApprovalRequest.interrupt_id))).all() == [by_type["approval"]]
    assert (await db.scalars(select(RoomQuestionWait.interrupt_id))).all() == [by_type["ask_user"]]

    source = RoomAssignmentStatusOutbox
    await db.flush()
    captured = (
        await db.execute(
            select(
                source.origin_kind,
                source.origin_id,
                source.wait_reason,
                source.recipient_user_id,
                source.object_version,
            ).where(
                source.assignment_id == rows.assignment.id,
                source.origin_kind.in_(("approval", "wait")),
            )
        )
    ).all()
    assert set(captured) == {
        (
            "approval",
            await db.scalar(select(ApprovalRequest.id)),
            "approval",
            rows.actor.user_id,
            1,
        ),
        ("wait", await db.scalar(select(RoomQuestionWait.id)), "question", rows.actor.user_id, 1),
    }


async def test_redelivery_cannot_replace_previously_recorded_interrupt_set(
    db: AsyncSession, saver: InMemorySaver
) -> None:
    rows = await seed_unit_room_execution(db)
    await _interrupt(db, rows, saver, APPROVAL)
    rows.run.metadata_json = {**(rows.run.metadata_json or {}), "room_interrupts": {"older": True}}
    await db.commit()
    assert await _record(db, rows) is None
    assert await _recorded_ids(db, rows) == {"older": True}
    await _empty_waits(db)


@pytest.mark.parametrize("invalid", ["run", "tenant", "interrupt", "consumed", "unknown", "legacy"])
async def test_boundary_refuses_checkpoint_with_insufficient_proof(
    db: AsyncSession, saver: InMemorySaver, invalid: str
) -> None:
    rows = await seed_unit_room_execution(db)
    await _interrupt(
        db,
        rows,
        saver,
        {"type": "unknown"} if invalid == "unknown" else APPROVAL,
        producer=uuid4() if invalid == "run" else None,
        tenant=uuid4() if invalid == "tenant" else None,
        consume=invalid == "consumed",
        legacy=invalid == "legacy",
    )
    if invalid == "interrupt":
        rows.run.interrupt_id = "another-interrupt-on-this-thread"
        await db.commit()
    assert await _record(db, rows) is None
    await _empty_waits(db)


@pytest.mark.parametrize("invalid", ["stale_attempt", "revoked_period"])
async def test_post_commit_delivery_rechecks_current_attempt_and_requester(
    db: AsyncSession, saver: InMemorySaver, monkeypatch: pytest.MonkeyPatch, invalid: str
) -> None:
    first = await seed_unit_room_execution(db)
    await _interrupt(db, first, saver, APPROVAL)
    if invalid == "stale_attempt":
        current = await next_room_attempt(db, first)
        assert current.conversation.id == first.conversation.id
        assert current.run.id != first.run.id
    else:
        first.period.ended_at = datetime.now(UTC)
    await db.commit()

    open_saver = Mock(return_value=saver)
    monkeypatch.setattr("app.agent_runtime.checkpointer.get_checkpointer", open_saver)
    assert await recording.record_interrupted_run(first.run.id, first.actor) == []
    open_saver.assert_not_called()
    await _empty_waits(db)


async def test_private_chat_keeps_its_ordinary_display(
    db: AsyncSession, saver: InMemorySaver
) -> None:
    conversation = await seed_conversation(db)
    run = await _interrupted_run(db, conversation)
    run.run_source = "CHAT"
    actor = OrgContext(
        tenant_id=conversation.tenant_id, org_id=conversation.org_id, user_id=run.user_id
    )
    chat = PausedChat(db, run, conversation, actor, saver)
    out = await chat.graph(wait=ask(APPROVAL)).ainvoke({"answers": []}, chat.config())
    [requested] = out["__interrupt__"]
    run.interrupt_id = requested.id
    await db.commit()

    [row] = await recording.record_interrupted_run(run.id, actor, secret_values=[])
    assert row.source == "chat" and row.room_assignment_id is None
    assert row.actions[0]["name"] == APPROVAL["action_requests"][0]["name"]
    assert row.actions[0]["args"] == APPROVAL["action_requests"][0]["args"]
    assert await db.scalar(select(RoomQuestionWait.id)) is None
