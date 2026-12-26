"""Protected turns can be answered once, from the inbox or together in chat."""

import asyncio
import os
from collections.abc import AsyncIterator
from typing import Any, NotRequired, TypedDict
from unittest.mock import AsyncMock
from uuid import UUID

import pytest
from fastapi.responses import StreamingResponse
from langchain_core.runnables import RunnableConfig
from langchain_core.tools import tool
from langgraph.checkpoint.postgres.aio import AsyncPostgresSaver
from langgraph.graph import END, START
from langgraph.graph.state import CompiledStateGraph
from langgraph.types import Command, interrupt
from sqlalchemy import select, text
from sqlalchemy.engine import make_url

from app.agent_runtime import checkpointer, langgraph_agent_stream_runner
from app.agent_runtime.langgraph_pending_inputs import pending_input_requested_events
from app.agent_runtime.protocol_persistence import persistable_protocol_event
from app.agent_runtime.runtime_config import AgentConfig
from app.approvals import inbox, recording
from app.approvals import service as approvals
from app.chat_recovery import fence
from app.config import settings
from app.conversation_gate.policy import current_web_ingress_policy
from app.credentials.creation import CredentialCreation
from app.guardrails.pinning import ADMISSION_METADATA_KEY, pin_run_guardrails
from app.models.agent import Agent
from app.models.approval_request import ApprovalRequest
from app.models.conversation_run import ConversationRun
from app.models.organization import Tenant
from app.routers import conversation_ag_ui_commands
from app.schemas.conversation_gate import SETTINGS_KEY, WEB_PUBLISHED_KEY, ConversationGateConfig
from app.services import (
    ag_ui_deferred_delivery,
    agent_execution_runtime,
    conversation_run_queue_worker,
    conversation_run_service,
    conversation_run_worker,
    conversation_stream_service,
    trace_storage,
)
from app.services.chat import attachment_inputs
from app.services.conversation_run_task_registry import RunTaskRegistry
from app.tenancy.checkpoint_audit import run_configurable
from tests.authz.unit_scope_fixture import create_test_credential, unit_context
from tests.integration.test_chat_steer_concurrency import ActiveChat, active_chat
from tests.integration.test_prepared_checkpoint_pg import pg_saver
from tests.test_ag_ui_pending_checkpoint import Answers, StateGraph, ask, question

__all__ = ["active_chat", "pg_saver"]

_BLOCKED = text("""
    WITH RECURSIVE blocked(pid) AS (
        SELECT pg_backend_pid()
        UNION
        SELECT activity.pid FROM pg_stat_activity activity, blocked
        WHERE activity.datname = current_database()
          AND blocked.pid = ANY(pg_blocking_pids(activity.pid))
    )
    SELECT count(*) - 1 FROM blocked
""")


@pytest.fixture
async def protected_chat(active_chat: ActiveChat) -> AsyncIterator[ActiveChat]:
    """The company is shared with the other tests on this database: put its settings back."""
    tenant_id = unit_context(active_chat.user_id).tenant_id
    async with active_chat.sessions.begin() as db:
        tenant = await db.get_one(Tenant, tenant_id)
        saved = dict(tenant.settings or {})
        tenant.settings = {
            **saved,
            SETTINGS_KEY: ConversationGateConfig(web_mode="enforce").model_dump(),
            WEB_PUBLISHED_KEY: True,
        }
    try:
        yield active_chat
    finally:
        async with active_chat.sessions.begin() as db:
            (await db.get_one(Tenant, tenant_id)).settings = saved


async def test_one_of_two_simultaneous_decisions_resumes_the_protected_run(
    protected_chat: ActiveChat, monkeypatch: pytest.MonkeyPatch
) -> None:
    chat = protected_chat
    scope = unit_context(chat.user_id)
    payload = {
        "action_requests": [{"name": "review_note", "args": {"text": "A note"}}],
        "review_configs": [
            {"action_name": "review_note", "allowed_decisions": ["approve", "reject"]}
        ],
    }
    wake = AsyncMock()
    monkeypatch.setattr(ag_ui_deferred_delivery, "dispatch_ag_ui_run", wake)
    monkeypatch.setattr(
        conversation_ag_ui_commands,
        "ag_ui_run_response",
        AsyncMock(
            side_effect=lambda *args: StreamingResponse(iter(()), media_type="text/event-stream")
        ),
    )
    dsn = make_url(os.environ["INTEGRATION_DATABASE_URL"]).set(drivername="postgresql")
    async with AsyncPostgresSaver.from_conn_string(
        dsn.render_as_string(hide_password=False)
    ) as saver:
        await saver.setup()
        monkeypatch.setattr(checkpointer, "_checkpointer", saver)
        builder = StateGraph(Answers)
        builder.add_node("review", ask(payload)).set_entry_point("review")
        graph = builder.compile(checkpointer=saver)
        config = run_configurable(str(chat.conversation_id), chat.run_id, scope.tenant_id)
        paused = await graph.ainvoke({"answers": []}, {"configurable": config}, durability="sync")
        (slot,) = paused["__interrupt__"]
        (event,) = await pending_input_requested_events(
            graph,
            {"configurable": config},
            run_id=str(chat.run_id),
            thread_id=str(chat.conversation_id),
            emitted=[],
        )
        async with chat.sessions.begin() as db:
            await trace_storage.append_events(
                db,
                conversation_id=chat.conversation_id,
                assistant_msg_id=str(chat.run_id),
                events_chunk=[persistable_protocol_event(event)],
            )
        async with chat.sessions() as db:
            policy = await current_web_ingress_policy(db, scope.tenant_id)
            assert (policy.mode, policy.surface) == ("enforce", "web_chat")
            run = await db.get_one(ConversationRun, chat.run_id)
            run.metadata_json = {ADMISSION_METADATA_KEY: policy.to_snapshot()}
            await conversation_run_service.transition_run(
                db, run, "interrupted", interrupt_id=slot.id
            )
            [row] = await approvals.record_pending(
                db,
                run,
                [approvals.PendingInterrupt(slot.id, payload)],
                origin=approvals.RunOrigin(),
            )
            approval_id = row.id
            await db.commit()

        async with (
            asyncio.timeout(30),
            asyncio.TaskGroup() as callers,
            chat.sessions.begin() as guard,
        ):
            await guard.get(Tenant, scope.tenant_id, with_for_update=True)
            inbox = callers.create_task(
                chat.client.post(
                    f"/api/approvals/{approval_id}/decision",
                    json={"decisions": [{"type": "approve"}]},
                )
            )
            card = callers.create_task(
                chat.client.post(
                    f"/api/conversations/{chat.conversation_id}/ag-ui/runs",
                    json={
                        "threadId": str(chat.conversation_id),
                        "runId": "moldy-card",
                        "messages": [],
                        "resume": [
                            {
                                "interruptId": slot.id,
                                "status": "resolved",
                                "payload": {"decisions": [{"type": "reject"}]},
                            }
                        ],
                    },
                )
            )
            while await guard.scalar(_BLOCKED) != 2:
                assert not inbox.done() and not card.done()
                await guard.execute(text("SELECT pg_stat_clear_snapshot()"))
                await asyncio.sleep(0.01)

    answers = {"inbox": inbox.result(), "chat": card.result()}
    assert sorted(answer.status_code for answer in answers.values()) == [200, 409], {
        name: answer.text for name, answer in answers.items()
    }
    [winner] = [name for name, answer in answers.items() if answer.status_code == 200]
    async with chat.sessions() as db:
        child = (
            await db.scalars(
                select(ConversationRun).where(ConversationRun.parent_run_id == chat.run_id)
            )
        ).one()
        row = await db.get_one(ApprovalRequest, approval_id)
        assert (row.channel, row.status, row.decision_no, row.resumed_run_id) == (
            winner,
            "approved" if winner == "inbox" else "rejected",
            1,
            child.id,
        )
    wake.assert_awaited_once_with(child.id)


class ReviewState(TypedDict):
    args: dict[str, str]
    approval: NotRequired[dict[str, Any]]
    answer: NotRequired[dict[str, Any]]


def _mixed_graph(saver: AsyncPostgresSaver, effects: list[tuple[str, str]]) -> CompiledStateGraph:
    @tool
    async def review_note(token: str, text: str) -> str:
        """Review a synthetic note."""
        effects.append((token, text))
        return "검토했습니다."

    async def review(state: ReviewState) -> dict[str, Any]:
        decision = interrupt(
            {
                "action_requests": [{"name": review_note.name, "args": state["args"]}],
                "review_configs": [
                    {"action_name": review_note.name, "allowed_decisions": ["approve", "reject"]}
                ],
            }
        )
        if decision["decisions"][0]["type"] == "approve":
            await review_note.ainvoke(state["args"])
        return {"approval": decision}

    def ask_when(state: ReviewState) -> dict[str, Any]:
        return {"answer": interrupt(question("언제 보낼까요?"))}

    builder = StateGraph(ReviewState)
    builder.add_node("review", review)
    builder.add_node("question", ask_when)
    for name in ("review", "question"):
        builder.add_edge(START, name).add_edge(name, END)
    return builder.compile(checkpointer=saver)


@pytest.mark.parametrize("persist", [False, True], ids=["checkpoint", "masked-events"])
async def test_protected_question_and_approval_finish_together_after_inbox_refusal(
    protected_chat: ActiveChat,
    pg_saver: AsyncPostgresSaver,
    monkeypatch: pytest.MonkeyPatch,
    persist: bool,
) -> None:
    chat = protected_chat
    scope = unit_context(chat.user_id)
    thread = str(chat.conversation_id)
    for module in (
        inbox,
        recording,
        fence,
        agent_execution_runtime,
        attachment_inputs,
        conversation_run_queue_worker,
        conversation_run_worker,
        conversation_stream_service,
    ):
        monkeypatch.setattr(module, "async_session", chat.sessions)
    monkeypatch.setattr(settings, "chat_run_execution", "api")
    monkeypatch.setattr(settings, "prepared_run_lease_enabled", False)
    registry = RunTaskRegistry()
    monkeypatch.setattr(conversation_run_worker, "_registry", registry)

    effects: list[tuple[str, str]] = []

    args = {"token": "private-fixture", "text": "보고서"}
    graph = _mixed_graph(pg_saver, effects)
    config: RunnableConfig = {
        "configurable": run_configurable(thread, chat.run_id, scope.tenant_id)
    }
    paused = await graph.ainvoke({"args": args}, config, durability="sync")
    slots = paused["__interrupt__"]
    [approval] = [item for item in slots if "action_requests" in item.value]
    [prompt] = [item for item in slots if item.value.get("type") == "ask_user"]

    async with chat.sessions() as db:
        run = await db.get_one(ConversationRun, chat.run_id)
        agent = await db.get_one(Agent, run.agent_id)
        credential = await create_test_credential(
            db, CredentialCreation("openai", "llm", {"api_key": "fixture-only"}), scope
        )
        agent.llm_credential_id = credential.id
        policy = await current_web_ingress_policy(db, scope.tenant_id)
        assert (policy.mode, policy.surface) == ("enforce", "web_chat")
        run.metadata_json = {ADMISSION_METADATA_KEY: policy.to_snapshot()}
        pinned = await pin_run_guardrails(
            db,
            run_id=run.id,
            conversation_id=chat.conversation_id,
            context=scope,
            agent_id=agent.id,
            runtime_profile="standard",
            resume=False,
        )
        assert pinned.conversation_gate == policy
        if persist:
            events = await pending_input_requested_events(
                graph, dict(config), run_id=str(chat.run_id), thread_id=thread, emitted=[]
            )
            stored = [persistable_protocol_event(event) for event in events]
            assert "<redacted>" in str(stored) and args["token"] not in str(stored)
            await trace_storage.append_events(
                db,
                conversation_id=chat.conversation_id,
                assistant_msg_id=str(run.id),
                events_chunk=stored,
            )
        await conversation_run_service.transition_run(
            db, run, "interrupted", interrupt_id=approval.id
        )
        [row] = await approvals.record_pending(
            db,
            run,
            [approvals.PendingInterrupt(approval.id, approval.value)],
            origin=approvals.RunOrigin(),
        )
        request_id, expires_at = row.id, row.expires_at
        await db.commit()

    approve = {"decisions": [{"type": "approve"}]}
    answer = {"decisions": [{"type": "respond", "message": "내일 오전"}]}
    refused = await chat.client.post(f"/api/approvals/{request_id}/decision", json=approve)
    assert (refused.status_code, refused.json()["error"]["code"]) == (409, "approval_in_chat")
    assert args["token"] not in refused.text and not effects
    waiting = await chat.client.get("/api/approvals")
    assert waiting.status_code == 200 and args["token"] not in waiting.text
    assert [item["id"] for item in waiting.json()["items"]] == [str(request_id)]
    children = select(ConversationRun).where(ConversationRun.parent_run_id == chat.run_id)
    async with chat.sessions() as db:
        [pending] = await approvals.pending_for_run(db, chat.run_id)
        assert (pending.id, pending.expires_at, pending.status) == (
            request_id,
            expires_at,
            "pending",
        )
        assert pending.decision_no == 0 and pending.resumed_run_id is None
        assert await db.scalar(children) is None
    assert {item.id for item in (await graph.aget_state(config)).interrupts} == {
        approval.id,
        prompt.id,
    }

    delivered = []

    async def resume_graph(
        cfg: AgentConfig, *, stream_input: Command, run_id: str, **_kwargs: Any
    ) -> AsyncIterator[str]:
        delivered.append((UUID(run_id), stream_input.resume))
        current = run_configurable(cfg.thread_id, UUID(run_id), scope.tenant_id)
        current["checkpoint_id"] = cfg.checkpoint_id
        await graph.ainvoke(stream_input, {"configurable": current}, durability="sync")
        yield 'event: message_end\ndata: {"content":"완료","usage":{}}\n\n'

    monkeypatch.setattr(langgraph_agent_stream_runner, "_run_langgraph_agent_stream", resume_graph)
    try:
        async with asyncio.timeout(60):
            resumed = await chat.client.post(
                f"/api/conversations/{thread}/ag-ui/runs",
                json={
                    "threadId": thread,
                    "runId": "answer-both",
                    "messages": [],
                    "resume": [
                        {"interruptId": prompt.id, "status": "resolved", "payload": answer},
                        {"interruptId": approval.id, "status": "resolved", "payload": approve},
                    ],
                },
            )
    finally:
        await registry.shutdown()
    assert resumed.status_code == 200, resumed.text
    assert "RUN_FINISHED" in resumed.text and "RUN_ERROR" not in resumed.text, resumed.text
    assert args["token"] not in resumed.text
    async with chat.sessions() as db:
        child = (await db.scalars(children)).one()
        assert child.status == "completed" and child.error_code is None
        assert (child.metadata_json or {})[ADMISSION_METADATA_KEY] == policy.to_snapshot()
        row = await db.get_one(ApprovalRequest, request_id)
        assert (row.channel, row.status, row.decision_no, row.resumed_run_id) == (
            "chat",
            "approved",
            1,
            child.id,
        )
        assert not await approvals.pending_for_run(db, chat.run_id)
        assert not await approvals.pending_for_run(db, child.id)
    assert delivered == [(child.id, {approval.id: approve, prompt.id: answer})]
    finished = await graph.aget_state(config)
    assert not finished.next and not finished.interrupts
    assert finished.values["approval"] == approve and finished.values["answer"] == answer
    assert effects == [("private-fixture", "보고서")]
    cleared = await chat.client.get("/api/approvals")
    assert cleared.status_code == 200 and not cleared.json()["items"]
