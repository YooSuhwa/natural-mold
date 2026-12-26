"""Drive an inbox decision into the graph, pausing worker pickup at chosen boundaries."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any
from uuid import UUID

import pytest
from deepagents import create_deep_agent
from httpx import Response
from langchain_core.messages import AIMessage, HumanMessage
from langchain_core.tools import tool
from langgraph.checkpoint.postgres.aio import AsyncPostgresSaver
from langgraph.types import Command
from sqlalchemy import select

from app.agent_runtime.langgraph_pending_inputs import pending_input_requested_events
from app.agent_runtime.protocol_persistence import persistable_protocol_event
from app.agent_runtime.runtime.connection_guard_order import bind_child_approval
from app.approvals import inbox, recording
from app.config import settings
from app.credentials.creation import CredentialCreation
from app.models import Agent, ApprovalRequest, ConversationRun, Notification
from app.models.audit_event import AuditEvent
from app.services import conversation_run_worker, trace_storage
from app.services.conversation_run_service import transition_run
from app.tenancy.checkpoint_audit import run_configurable
from tests.authz.f07_support import FakeToolModel
from tests.authz.unit_scope_fixture import create_test_credential, unit_context
from tests.integration.test_chat_steer_concurrency import ActiveChat


def _model(*calls: dict[str, Any]) -> FakeToolModel:
    return FakeToolModel(responses=[AIMessage(content="", tool_calls=list(calls)), AIMessage("끝")])


def _graph(saver: AsyncPostgresSaver, count: int, effects: list[tuple[str, str]]) -> Any:
    @tool
    async def send_note(token: str, text: str) -> str:
        """Send a note."""
        effects.append((token, text))
        return "ok"

    @tool
    async def review_note(api_key: str, text: str) -> str:
        """Review a note."""
        effects.append((api_key, text))
        return "ok"

    allow: Any = {"allowed_decisions": ["approve", "edit", "reject"]}
    if count == 1:
        call = {"name": "send_note", "id": "send", "args": {"token": "private-0", "text": "0"}}
        return create_deep_agent(
            model=_model(call),
            tools=[send_note],
            interrupt_on={"send_note": allow},
            checkpointer=saver,
        )
    children: list[Any] = []
    calls = []
    for index in range(count):
        name = f"reviewer-{index}"
        args = {"api_key": f"private-{index}", "text": str(index)}
        children.append(
            {
                "name": name,
                "description": name,
                "system_prompt": "Review a note.",
                "model": _model({"name": "review_note", "id": f"note-{index}", "args": args}),
                "tools": [review_note],
                "interrupt_on": {"review_note": allow},
            }
        )
        calls.append(
            {
                "name": "task",
                "id": f"task-{index}",
                "args": {"subagent_type": name, "description": "review"},
            }
        )
    guarded: list[Any] = [bind_child_approval(child, None, None) for child in children]
    return create_deep_agent(model=_model(*calls), subagents=guarded, checkpointer=saver)


@dataclass
class ParallelChat:
    chat: ActiveChat
    saver: AsyncPostgresSaver
    pickup: list[tuple[UUID, Any]] = field(default_factory=list)
    effects: list[tuple[str, str]] = field(default_factory=list)
    events: bool = True
    graph: Any = field(init=False)

    async def start(self, count: int, *, events: bool = True) -> list[ApprovalRequest]:
        self.graph = _graph(self.saver, count, self.effects)
        self.events = events
        await self._drive(self.chat.run_id, {"messages": [HumanMessage("go")]}, record=True)
        rows = await self.rows()
        assert len(rows) == count
        async with self.chat.sessions() as db:
            run = await db.get_one(ConversationRun, self.chat.run_id)
            assert run.interrupt_id in {row.interrupt_id for row in rows}
            return sorted(rows, key=lambda row: row.interrupt_id != run.interrupt_id)

    async def resume(self, *, record: bool = True) -> UUID:
        [(run_id, payload)] = self.pickup
        self.pickup.clear()
        async with self.chat.sessions() as db:
            run = await db.get_one(ConversationRun, run_id, with_for_update=True)
            await transition_run(db, run, "running", worker_instance_id="approval-test")
            await db.commit()
        await self._drive(run_id, Command(resume=payload), record=record)
        return run_id

    async def _drive(self, run_id: UUID, payload: Any, *, record: bool) -> None:
        thread = str(self.chat.conversation_id)
        ctx = unit_context(self.chat.user_id)
        config = {"configurable": run_configurable(thread, run_id, ctx.tenant_id)}
        result = await self.graph.ainvoke(payload, config, durability="sync")
        slots = result.get("__interrupt__")
        async with self.chat.sessions() as db:
            run = await db.get_one(ConversationRun, run_id, with_for_update=True)
            if slots:
                if self.events:
                    events = await pending_input_requested_events(
                        self.graph, config, run_id=str(run.id), thread_id=thread, emitted=[]
                    )
                    persisted = [persistable_protocol_event(event) for event in events]
                    assert persisted and "<redacted>" in str(persisted)
                    await trace_storage.append_events(
                        db,
                        conversation_id=self.chat.conversation_id,
                        assistant_msg_id=str(run.id),
                        events_chunk=persisted,
                    )
                await transition_run(db, run, "interrupted", interrupt_id=slots[0].id)
            else:
                await transition_run(db, run, "completed")
            await db.commit()
        if slots and record:
            await recording.record_interrupted_run(run_id, ctx, secret_values=())

    async def rows(self) -> list[ApprovalRequest]:
        async with self.chat.sessions() as db:
            return list(
                await db.scalars(
                    select(ApprovalRequest).where(
                        ApprovalRequest.conversation_id == self.chat.conversation_id
                    )
                )
            )

    async def decide(self, row: ApprovalRequest, decision: str) -> Response:
        action: dict[str, Any] = {"type": decision}
        if decision == "edit":
            args = row.actions[0]["args"]
            action["edited_action"] = {"args": {**args, "text": f"new-{args['text']}"}}
        response = await self.chat.client.post(
            f"/api/approvals/{row.id}/decision", json={"decisions": [action]}
        )
        assert "private-" not in response.text
        return response

    async def audit(self) -> list[str]:
        async with self.chat.sessions() as db:
            events = await db.scalars(
                select(AuditEvent)
                .where(
                    AuditEvent.action == "conversation.message_resume",
                    AuditEvent.target_id == str(self.chat.conversation_id),
                )
                .order_by(AuditEvent.created_at)
            )
            return [(event.event_metadata or {})["interrupt_id"] for event in events]

    async def expired_notices(self) -> list[UUID | None]:
        async with self.chat.sessions() as db:
            notices = await db.scalars(
                select(Notification).where(
                    Notification.user_id == self.chat.user_id,
                    Notification.kind == "approval.decided",
                )
            )
            return [note.target_id for note in notices if note.payload["status"] == "expired"]


@pytest.fixture
async def parallel_chat(
    active_chat: ActiveChat,
    pg_saver: AsyncPostgresSaver,
    monkeypatch: pytest.MonkeyPatch,
) -> ParallelChat:
    chat = ParallelChat(active_chat, pg_saver)
    async with active_chat.sessions() as db:
        run = await db.get_one(ConversationRun, active_chat.run_id)
        agent = await db.get_one(Agent, run.agent_id)
        credential = await create_test_credential(
            db,
            CredentialCreation("openai", "llm", {"api_key": "x"}),
            unit_context(active_chat.user_id),
        )
        agent.llm_credential_id = credential.id
        await db.commit()

    async def pickup(*, run_id: UUID, input_payload: Any, **kwargs: Any) -> None:
        chat.pickup.append((run_id, input_payload))

    monkeypatch.setattr(settings, "chat_run_execution", "api")
    monkeypatch.setattr(recording, "async_session", active_chat.sessions)
    monkeypatch.setattr("app.approvals.emergency.async_session", active_chat.sessions)
    monkeypatch.setattr(inbox, "async_session", active_chat.sessions)
    monkeypatch.setattr(conversation_run_worker, "start_conversation_run", pickup)
    return chat
