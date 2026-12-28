"""Workflow W2c: a tool approval inside an agent step waits, then the step resumes."""

from __future__ import annotations

import uuid
from dataclasses import replace
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock

import pytest
import sqlalchemy as sa
from fastapi.responses import StreamingResponse
from httpx import AsyncClient
from langchain_core.messages import AIMessage, ToolMessage
from sqlalchemy.ext.asyncio import AsyncSession

from app.agent_runtime.run_error_codes import run_error_code
from app.agent_runtime.runtime.model_response_content import OutputLimitError
from app.agent_runtime.structured_output import OUTPUT_TOOL, structured_outcome
from app.approvals import recording
from app.approvals.service import PendingInterrupt
from app.config import settings
from app.guardrails.history import BLOCKED_SLOTS
from app.models.approval_request import ApprovalRequest
from app.models.conversation import Conversation
from app.models.conversation_run import ConversationRun
from app.models.job import Job
from app.models.workflow import WorkflowRun, WorkflowStepRun
from app.services import ag_ui_delivery_resume, ag_ui_resume
from app.services.ag_ui_pending_checkpoint import PendingCheckpoint
from app.workflows import agent_step, tool_waits
from tests.authz.unit_scope_fixture import unit_context
from tests.conftest import TEST_USER_ID
from tests.connections.fakes import DelegatedProvider
from tests.connections.fakes import owners_calendar as owners_calendar
from tests.test_approval_inbox import _started
from tests.test_asked_calls import ask
from tests.test_conversations_router import completed_local_run as completed_local_run
from tests.test_workflow_runs import FakeAgent, _job, _published, _start, publish
from tests.tool_gateway.test_preapproval_resume import local_worker as local_worker
from tests.tool_gateway.test_schedule_approvals import (
    QUESTION,
    SENT,
    Schedule,
    approve,
    let_it_expire,
    purge,
    set_connection,
)
from tests.tool_gateway.test_schedule_approvals import schedule as schedule
from tests.workflow_fixtures import CLASSIFY_SCHEMA

pytestmark = pytest.mark.usefixtures("concurrent_sqlite_sessions")

MAIL = {
    "action_requests": [{"name": "send_mail", "args": {"to": "a@example.com"}}],
    "review_configs": [{"action_name": "send_mail", "allowed_decisions": ["approve", "reject"]}],
}


@pytest.fixture
def fake(monkeypatch: pytest.MonkeyPatch) -> FakeAgent:
    agent = FakeAgent()
    monkeypatch.setattr(agent_step, "execute_agent_invoke_structured", agent)
    return agent


@pytest.fixture
def paused(monkeypatch: pytest.MonkeyPatch) -> list[PendingInterrupt]:
    """The step's graph stops before ``send_mail`` (what the checkpoint would hold)."""
    interrupts = [PendingInterrupt("int-1", MAIL)]

    async def checkpoint(_: uuid.UUID) -> list[PendingInterrupt]:
        return list(interrupts)

    monkeypatch.setattr(recording, "checkpoint_interrupts", checkpoint)
    return interrupts


async def _waiting_step(client: AsyncClient, db: AsyncSession, fake: FakeAgent) -> Any:
    workflow_id, _ = await _published(client, db)
    fake.answers.append({"category": "bug", "urgent": False})
    run = await _start(client, workflow_id)
    assert await _job(run["id"]) == {"outcome": "waiting"}
    step = await db.scalar(sa.select(WorkflowStepRun).where(WorkflowStepRun.node_id == "classify"))
    assert step is not None
    return run, step


@pytest.mark.asyncio
async def test_an_approval_inside_a_step_waits_with_the_step_on_the_request(
    client: AsyncClient, db: AsyncSession, fake: FakeAgent, paused: list[PendingInterrupt]
) -> None:
    run, step = await _waiting_step(client, db, fake)
    cfg, _ = fake.calls[0]
    assert cfg.unattended_approval == "wait"
    assert step.status == "waiting"
    detail = (await client.get(f"/api/workflow-runs/{run['id']}")).json()
    assert detail["status"] == "waiting"
    conversation_run = await db.get(ConversationRun, step.conversation_run_id)
    assert conversation_run is not None and conversation_run.status == "interrupted"
    (request,) = (await client.get("/api/approvals")).json()["items"]
    assert (request["kind"], request["source"], request["workflow_run_id"]) == (
        "tool",
        "workflow",
        run["id"],
    )
    row = await db.get(ApprovalRequest, uuid.UUID(request["id"]))
    assert row is not None and row.workflow_step_run_id == step.id
    assert await _job(run["id"]) == {"outcome": "waiting"}


async def _resumed(db: AsyncSession, step: WorkflowStepRun, status: str) -> ConversationRun:
    """The run the chat resume path accepted for the decision (parent = the step's run)."""
    origin = await db.get(ConversationRun, step.conversation_run_id)
    assert origin is not None
    resumed = ConversationRun(
        conversation_id=origin.conversation_id,
        agent_id=origin.agent_id,
        user_id=origin.user_id,
        org_id=origin.org_id,
        tenant_id=origin.tenant_id,
        parent_run_id=origin.id,
        source="resume",
        status=status,
        run_source="CHAT",
    )
    db.add(resumed)
    await db.commit()
    return resumed


def _answer(args: dict[str, Any]) -> dict[str, Any]:
    call = AIMessage(content="", tool_calls=[{"name": OUTPUT_TOOL, "args": args, "id": "c9"}])
    return {"messages": [call, ToolMessage(content="ok", tool_call_id="c9")]}


@pytest.mark.asyncio
async def test_the_resumed_step_answers_in_its_schema_and_the_run_continues(
    client: AsyncClient,
    db: AsyncSession,
    fake: FakeAgent,
    paused: list[PendingInterrupt],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    run, step = await _waiting_step(client, db, fake)
    origin = await db.get(ConversationRun, step.conversation_run_id)
    assert origin is not None

    cfg = SimpleNamespace(output_schema=None, unattended_approval=None)
    await tool_waits.adapt_resume(db, origin, cfg)  # type: ignore[arg-type]
    assert (cfg.output_schema, cfg.unattended_approval) == (CLASSIFY_SCHEMA, "wait")

    resumed = await _resumed(db, step, "completed")
    chained = SimpleNamespace(output_schema=None, unattended_approval=None)
    await tool_waits.adapt_resume(db, resumed, chained)  # type: ignore[arg-type]
    assert chained.output_schema == CLASSIFY_SCHEMA

    async def answer(*_: Any) -> Any:
        return structured_outcome(
            _answer({"category": "bug", "urgent": False, "x": "sk-live-secret-1"}), CLASSIFY_SCHEMA
        )

    monkeypatch.setattr(tool_waits, "_answer", answer)
    await tool_waits.settle(resumed.id, "completed", unit_context(TEST_USER_ID))
    await db.refresh(step)
    assert step.status == "failed" and step.error_code == "output_schema_invalid"


@pytest.mark.asyncio
async def test_a_resumed_step_that_a_guardrail_stopped_says_so(
    client: AsyncClient,
    db: AsyncSession,
    fake: FakeAgent,
    paused: list[PendingInterrupt],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _, step = await _waiting_step(client, db, fake)
    resumed = await _resumed(db, step, "completed")
    notice = AIMessage("보내지 않았습니다.", response_metadata={BLOCKED_SLOTS: []})

    async def answer(*_: Any) -> Any:
        return structured_outcome({"messages": [notice]}, CLASSIFY_SCHEMA)

    monkeypatch.setattr(tool_waits, "_answer", answer)
    await tool_waits.settle(resumed.id, "completed", unit_context(TEST_USER_ID))
    await db.refresh(step)
    assert (step.status, step.error_code) == ("failed", "guardrail_blocked")
    assert step.error_message and "가드레일" in step.error_message


@pytest.mark.asyncio
async def test_a_valid_resumed_answer_completes_the_run(
    client: AsyncClient,
    db: AsyncSession,
    fake: FakeAgent,
    paused: list[PendingInterrupt],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    run, step = await _waiting_step(client, db, fake)
    resumed = await _resumed(db, step, "completed")

    saver = AsyncMock()
    saver.aget_tuple.return_value = SimpleNamespace(
        checkpoint={"channel_values": {}, "channel_versions": {"messages": "v2"}},
        config={"configurable": {"thread_id": str(step.conversation_id), "checkpoint_id": "end"}},
    )
    messages = _answer({"category": "bug", "urgent": False})["messages"]
    saver.aget_delta_channel_history.return_value = {
        "messages": {"seed": [], "writes": [("model", "messages", messages)]}
    }
    monkeypatch.setattr("app.agent_runtime.checkpointer.get_checkpointer", lambda: saver)
    await tool_waits.settle(resumed.id, "interrupted", unit_context(TEST_USER_ID))
    await db.refresh(step)
    assert step.status == "waiting"
    await tool_waits.settle(resumed.id, "completed", unit_context(TEST_USER_ID))
    await db.refresh(step)
    assert (step.status, step.output) == ("completed", {"category": "bug", "urgent": False})
    stored = await db.get(WorkflowRun, uuid.UUID(run["id"]))
    assert stored is not None
    await db.refresh(stored)
    assert stored.status == "running"
    keys = (
        await db.scalars(sa.select(Job.idempotency_key).where(Job.type == "workflow.run"))
    ).all()
    assert f"{run['id']}:{resumed.id}" in keys
    assert await _job(run["id"]) == {"outcome": "completed"}
    detail = (await client.get(f"/api/workflow-runs/{run['id']}")).json()
    assert detail["output"] == {"category": "bug", "note": "분류: bug"}
    assert len(fake.calls) == 1
    await tool_waits.settle(resumed.id, "completed", unit_context(TEST_USER_ID))
    await db.refresh(step)
    assert step.status == "completed"


@pytest.mark.asyncio
async def test_a_failed_resume_fails_the_step(
    client: AsyncClient, db: AsyncSession, fake: FakeAgent, paused: list[PendingInterrupt]
) -> None:
    run, step = await _waiting_step(client, db, fake)
    resumed = await _resumed(db, step, "failed")
    await tool_waits.settle(resumed.id, "failed", unit_context(TEST_USER_ID))
    assert await _job(run["id"]) == {"outcome": "failed"}
    detail = (await client.get(f"/api/workflow-runs/{run['id']}")).json()
    assert detail["error_code"] == "agent_failed"


@pytest.mark.asyncio
async def test_a_resumed_answer_cut_at_the_output_limit_says_so(
    client: AsyncClient, db: AsyncSession, fake: FakeAgent, paused: list[PendingInterrupt]
) -> None:
    run, step = await _waiting_step(client, db, fake)
    resumed = await _resumed(db, step, "failed")
    resumed.error_code = run_error_code(OutputLimitError(), "stream_error")
    await db.commit()
    await tool_waits.settle(resumed.id, "failed", unit_context(TEST_USER_ID))
    assert await _job(run["id"]) == {"outcome": "failed"}
    detail = (await client.get(f"/api/workflow-runs/{run['id']}")).json()
    assert detail["error_code"] == "output_truncated"
    assert detail["error_message"] == "에이전트 답이 길이 제한에서 잘렸습니다"


@pytest.mark.asyncio
async def test_requests_retired_without_a_decision_fail_the_step(
    client: AsyncClient, db: AsyncSession, fake: FakeAgent, paused: list[PendingInterrupt]
) -> None:
    run, step = await _waiting_step(client, db, fake)
    row = await db.scalar(sa.select(ApprovalRequest))
    assert row is not None
    row.status, row.reason = "canceled", "emergency_stop"
    await db.commit()
    await tool_waits.abandon(unit_context(TEST_USER_ID), [row.id])
    await db.refresh(step)
    assert (step.status, step.error_code) == ("failed", "emergency_stop")
    assert await _job(run["id"]) == {"outcome": "failed"}


@pytest.mark.asyncio
async def test_settle_ignores_runs_that_are_not_workflow_steps(db: AsyncSession) -> None:
    await tool_waits.settle(uuid.uuid4(), "completed", unit_context(TEST_USER_ID))


def test_the_answer_is_read_from_the_last_model_turn_only() -> None:
    valid = {"category": "bug", "urgent": False}
    stale = AIMessage(content="", tool_calls=[{"name": OUTPUT_TOOL, "args": valid, "id": "a"}])
    later = AIMessage(content="다른 답")
    assert structured_outcome({"messages": [stale, later]}, CLASSIFY_SCHEMA).status == (
        "schema_invalid"
    )
    ok = structured_outcome(_answer({"category": "other", "urgent": True}), CLASSIFY_SCHEMA)
    assert (ok.status, ok.value) == ("ok", {"category": "other", "urgent": True})


@pytest.mark.asyncio
async def test_the_chat_resume_path_keeps_the_workflow_steps_configuration(
    client: AsyncClient,
    db: AsyncSession,
    fake: FakeAgent,
    paused: list[PendingInterrupt],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _, step = await _waiting_step(client, db, fake)
    origin = await db.get(ConversationRun, step.conversation_run_id)
    assert origin is not None
    conversation = await db.get(Conversation, origin.conversation_id)
    assert conversation is not None

    checkpoint_id = str(uuid.uuid4())
    pending = PendingCheckpoint(
        checkpoint_id=checkpoint_id,
        interrupts=[{"id": "int-1", "value": MAIL, "ns": []}],
        expires_at={},
    )
    for service in (ag_ui_resume, ag_ui_delivery_resume):
        monkeypatch.setattr(service, "read_pending_checkpoint", AsyncMock(return_value=pending))

    async def detached_response(*_: Any) -> StreamingResponse:
        return StreamingResponse(iter([": accepted\n\n"]), media_type="text/event-stream")

    monkeypatch.setattr(
        "app.routers.conversation_ag_ui_commands.ag_ui_run_response", detached_response
    )
    started = _started(
        monkeypatch, "app.services.conversation_run_queue_worker.start_conversation_run"
    )
    response = await client.post(
        f"/api/conversations/{conversation.id}/ag-ui/runs",
        json={
            "threadId": str(conversation.id),
            "runId": str(uuid.uuid4()),
            "protocolVersion": "1.0",
            "messages": [],
            "resume": [
                {
                    "interruptId": "int-1",
                    "status": "resolved",
                    "payload": {"decisions": [{"type": "approve"}]},
                }
            ],
        },
    )
    assert response.status_code == 200, response.text
    resume = await db.scalar(
        sa.select(ConversationRun).where(ConversationRun.parent_run_id == origin.id)
    )
    assert resume is not None
    [launch] = started
    cfg = launch["cfg"]
    assert (cfg.run_path, cfg.output_schema, cfg.unattended_approval) == (
        "workflow",
        CLASSIFY_SCHEMA,
        "wait",
    )
    rebuilt = launch["config_transform"](
        replace(cfg, run_path="chat", unattended_approval="block", output_schema=None)
    )
    assert (rebuilt.run_path, rebuilt.output_schema, rebuilt.unattended_approval) == (
        "workflow",
        CLASSIFY_SCHEMA,
        "wait",
    )
    resumed = await db.get(ConversationRun, launch["run_id"])
    assert resumed is not None and resumed.parent_run_id == origin.id


@pytest.mark.usefixtures("local_worker")
@pytest.mark.parametrize(("policy", "sent"), [("warn", [SENT]), ("enforce", [])])
async def test_an_approved_step_goes_on_as_it_started(
    schedule: Schedule,
    owners_calendar: DelegatedProvider,
    monkeypatch: pytest.MonkeyPatch,
    policy: str,
    sent: list[str],
) -> None:
    """A question of the step would keep the workflow waiting, and an account without allowed
    hosts stays where the first run had it."""
    monkeypatch.setattr(settings, "credential_empty_hosts_policy", policy)
    answer = ask(OUTPUT_TOOL, {"category": "bug", "urgent": False}, "answer")
    schedule.model.steps = [purge(), QUESTION, answer]
    run = await _start(schedule.client, await publish(schedule.client, schedule.agent.id))
    assert await _job(run["id"]) == {"outcome": "waiting"}

    await approve(schedule.client)
    assert await _job(run["id"]) == {"outcome": "completed"}
    assert schedule.sent == sent
    assert schedule.model.offered[-1] == schedule.model.offered[0]


@pytest.mark.usefixtures("local_worker")
async def test_a_step_that_cannot_go_on_fails_when_its_card_expires(schedule: Schedule) -> None:
    run = await _start(schedule.client, await publish(schedule.client, schedule.agent.id))
    assert await _job(run["id"]) == {"outcome": "waiting"}

    await set_connection(schedule.tool, "revoked")
    await let_it_expire()
    assert await _job(run["id"]) == {"outcome": "failed"}
    detail = (await schedule.client.get(f"/api/workflow-runs/{run['id']}")).json()
    step = detail["steps"][-1]
    assert (step["status"], step["error_code"]) == ("failed", "approval_expired")


@pytest.mark.asyncio
async def test_a_step_keeps_waiting_while_another_request_is_pending(
    client: AsyncClient, db: AsyncSession, fake: FakeAgent, paused: list[PendingInterrupt]
) -> None:
    run, step = await _waiting_step(client, db, fake)
    row = await db.scalar(sa.select(ApprovalRequest))
    assert row is not None
    other = ApprovalRequest(
        **{
            column.name: getattr(row, column.name)
            for column in ApprovalRequest.__table__.columns
            if column.name not in ("id", "interrupt_id", "created_at", "updated_at")
        },
        interrupt_id="int-2",
    )
    db.add(other)
    row.status = "canceled"
    await db.commit()
    await tool_waits.abandon(unit_context(TEST_USER_ID), [row.id])
    await db.refresh(step)
    assert step.status == "waiting"


@pytest.mark.asyncio
async def test_a_later_wait_in_the_chain_inherits_the_step(
    client: AsyncClient, db: AsyncSession, fake: FakeAgent, paused: list[PendingInterrupt]
) -> None:
    from app.approvals.service import RunOrigin, record_pending

    _, step = await _waiting_step(client, db, fake)
    first = await db.scalar(sa.select(ApprovalRequest))
    resumed = await _resumed(db, step, "interrupted")
    assert first is not None
    first.resumed_run_id = resumed.id
    await db.commit()
    (later,) = await record_pending(
        db, resumed, [PendingInterrupt("int-9", MAIL)], origin=RunOrigin()
    )
    assert (later.source, later.workflow_run_id, later.workflow_step_run_id) == (
        "workflow",
        step.run_id,
        step.id,
    )
