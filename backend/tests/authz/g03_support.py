"""Seeds for the G-03/G-06 resume tests: an interrupted run with its pending interrupt."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime
from typing import Any

import pytest
from langchain_core.messages import HumanMessage
from langgraph.checkpoint.memory import InMemorySaver
from langgraph.graph import END, START, MessagesState, StateGraph
from langgraph.types import interrupt
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.agent_runtime import checkpointer
from app.agent_runtime.protocol_events import stored_protocol_event
from app.models.agent import Agent
from app.models.conversation import Conversation
from app.models.conversation_run import ConversationRun
from app.models.message_event import MessageEvent
from app.models.model import Model
from app.models.user import User
from app.services import ag_ui_resume
from app.services.ag_ui_pending_checkpoint import PendingCheckpoint, _interrupt_value
from app.services.ag_ui_server_submission import server_run_id
from app.tenancy.checkpoint_audit import run_configurable
from tests.authz.unit_scope_fixture import TEST_ORG_ID, TEST_TENANT_ID, ensure_unit_scope
from tests.conftest import TEST_USER_ID, override_get_current_user

__all__ = ["seed_conversation"]


async def seed_conversation(db: AsyncSession) -> Conversation:
    await ensure_unit_scope(db, await override_get_current_user())
    user = await db.get(User, TEST_USER_ID)
    if user is None:
        user = User(id=TEST_USER_ID, email="protocol@test.dev", name="Protocol User")
        db.add(user)

    model = Model(provider="openai", model_name="gpt-4o", display_name="GPT-4o")
    db.add(model)
    await db.flush()

    agent = Agent(
        user_id=user.id,
        name="Protocol Agent",
        system_prompt="You are helpful.",
        model_id=model.id,
        org_id=TEST_ORG_ID,
        tenant_id=TEST_TENANT_ID,
    )
    db.add(agent)
    await db.flush()

    conversation = Conversation(
        agent_id=agent.id,
        title="Protocol Conversation",
        org_id=TEST_ORG_ID,
        tenant_id=TEST_TENANT_ID,
        user_id=agent.user_id,
        agent_name_snapshot=agent.name,
        last_activity_at=datetime.now(UTC),
    )
    db.add(conversation)
    await db.commit()
    return conversation


def auth_payload(attempt: int = 1) -> dict[str, Any]:
    item = {
        "resource_type": "mcp_server",
        "resource_name": "Slack",
        "tool_names": ["post_message"],
        "credential_id": "cred-1",
        "fixable_by": "me",
        "connect": {"kind": "oauth"},
    }
    return {
        "type": "auth_required",
        "reason": "expired",
        "items": [item],
        "allowed_decisions": ["respond"],
        "attempt": attempt,
    }


def approval_payload() -> dict[str, Any]:
    return {
        "action_requests": [
            {"name": "execute_in_skill", "args": {"command": "python a.py"}},
            {"name": "send_email", "args": {"to": "a@example.com"}},
        ],
        "review_configs": [
            {"action_name": "execute_in_skill", "allowed_decisions": ["approve", "reject"]},
            {"action_name": "send_email", "allowed_decisions": ["approve", "edit", "reject"]},
        ],
    }


async def seed_interrupted(
    db: AsyncSession,
    conversation: Conversation,
    *payloads: dict[str, Any],
    iid: str = "intr-1",
    run_id: uuid.UUID | None = None,
) -> uuid.UUID:
    """An interrupted run whose events asked ``payloads`` in order under ``iid``."""

    run_id = run_id or uuid.uuid4()
    db.add(
        ConversationRun(
            id=run_id,
            conversation_id=conversation.id,
            agent_id=conversation.agent_id,
            user_id=TEST_USER_ID,
            org_id=conversation.org_id,
            tenant_id=conversation.tenant_id,
            source="chat",
            status="interrupted",
            is_active=False,
            interrupt_id=iid,
        )
    )
    events = [
        stored_protocol_event(
            run_id=str(run_id),
            thread_id=str(conversation.id),
            seq=index + 1,
            method="input.requested",
            namespace=[],
            data={"interrupt_id": iid, "payload": payload},
            event_id=f"input-{index}",
        )
        for index, payload in enumerate(payloads)
    ]
    db.add(
        MessageEvent(
            conversation_id=conversation.id,
            assistant_msg_id=str(run_id),
            events=events,
            status="completed",
        )
    )
    await db.commit()
    return run_id


async def seed_native_interrupt(
    db: AsyncSession,
    conversation: Conversation,
    monkeypatch: pytest.MonkeyPatch,
    *payloads: dict[str, Any],
) -> str:
    saver = InMemorySaver()
    monkeypatch.setattr(checkpointer, "_checkpointer", saver)
    run_id = uuid.uuid4()

    def wait(state: MessagesState) -> dict[str, Any]:
        interrupt(payloads[-1])
        return {}

    graph = (
        StateGraph(MessagesState)
        .add_node("wait", wait)
        .add_edge(START, "wait")
        .add_edge("wait", END)
        .compile(checkpointer=saver)
    )
    result = await graph.ainvoke(
        {"messages": [HumanMessage(id="first-turn", content="Use my connection")]},
        {"configurable": run_configurable(str(conversation.id), run_id, conversation.tenant_id)},
    )
    (pending,) = result["__interrupt__"]
    await seed_interrupted(db, conversation, *payloads, iid=pending.id, run_id=run_id)
    return str(pending.id)


def web_run_id() -> str:
    """As the browser writes it: a protected chat may read digits as a phone number."""
    return server_run_id("moldy-", uuid.uuid4())


def ag_ui_run_input(conversation_id: uuid.UUID | str, **overrides: Any) -> dict[str, Any]:
    return {
        "threadId": str(conversation_id),
        "runId": web_run_id(),
        "protocolVersion": "1.0",
        "messages": [{"id": "g03-message", "role": "user", "content": "hi"}],
        **overrides,
    }


def ag_ui_resume_input(
    conversation_id: uuid.UUID, response: Any, iid: str = "intr-1"
) -> dict[str, Any]:
    return ag_ui_run_input(
        conversation_id,
        messages=[],
        resume=[{"interruptId": iid, "status": "resolved", "payload": response}],
    )


def stub_pending_checkpoint(monkeypatch: Any, iid: str, payload: dict[str, Any]) -> None:
    kind, value = _interrupt_value(iid, payload)

    async def checkpoint(*_args: Any, **_kwargs: Any) -> PendingCheckpoint:
        return PendingCheckpoint(
            checkpoint_id="1efbe686-5974-6001-8001-9f28cf4621a2",
            interrupts=[{"id": iid, "value": value, "ns": []}],
            native_kinds={iid: kind},
            expires_at={},
        )

    monkeypatch.setattr(ag_ui_resume, "read_pending_checkpoint", checkpoint)


async def resume_runs(db: AsyncSession, conversation: Conversation) -> list[ConversationRun]:
    rows = await db.scalars(
        select(ConversationRun).where(
            ConversationRun.conversation_id == conversation.id,
            ConversationRun.source == "resume",
        )
    )
    return list(rows)
