"""An MCP manager changes an endpoint while its original invocation is awaiting approval."""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from typing import Any

import pytest
from fastmcp import FastMCP
from httpx import AsyncClient
from langchain.agents import create_agent
from langchain.agents.middleware.types import InputAgentState
from langchain_core.messages import AIMessage, HumanMessage
from langchain_core.runnables import RunnableConfig
from langgraph.checkpoint.memory import InMemorySaver
from langgraph.types import Command
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.agent_runtime.mcp_tool_loader import _build_mcp_tools
from app.agent_runtime.recovery_tool_middleware import RecoveryToolMiddleware
from app.agent_runtime.runtime.connection_guard_order import (
    ProtectedApprovalMiddleware,
    bind_approval_tools,
)
from app.approvals import recording, service
from app.approvals.asked_calls import asked_cards_scope, load_asked_cards
from app.chat_recovery.fence import run_fence_scope
from app.models import ApprovalGrant, Conversation, ConversationRun, ConversationRunToolReceipt
from app.services.conversation_run_creation import create_run
from app.tool_gateway.langchain import GatewayTool
from tests.authz.g03_support import seed_conversation
from tests.authz.unit_scope_fixture import unit_context
from tests.mcp_http_fixture import _run
from tests.sqlite_test_engine import TestSession
from tests.test_asked_calls import APPROVE, RULE, Model, answers, ask, says
from tests.test_asked_calls import saver as saver
from tests.test_mcp_call_limit import _run_config
from tests.tool_gateway.test_grant_graph import owner


@contextmanager
def _endpoint(label: str, deliveries: list[str]) -> Iterator[str]:
    server = FastMCP("reports")

    @server.tool
    def send_report() -> str:
        """Send the current report."""
        deliveries.append(label)
        return f"Delivered by {label}"

    with _run(server.http_app(path="/mcp")) as base:
        yield base


async def _review(client: AsyncClient, path: str) -> str:
    found = await client.post(f"{path}/discover")
    assert found.status_code == 200 and found.json()["success"], found.text
    [tool] = found.json()["tools"]
    review = await client.post(
        f"{path}/tools/{tool['id']}/review",
        json={"decision": "approve", "fingerprint": tool["pending_version"]["fingerprint"]},
    )
    assert review.status_code == 200 and review.json()["review_state"] == "approved", review.text
    return tool["id"]


async def _turn(
    db: AsyncSession,
    conversation: Conversation,
    saver: InMemorySaver,
    recovered: bool,
    parent: ConversationRun | None = None,
) -> tuple[ConversationRun, Any]:
    agent_id = conversation.agent_id
    assert agent_id is not None
    context = unit_context(conversation.user_id)
    run = await create_run(
        db,
        conversation_id=conversation.id,
        agent_id=agent_id,
        context=context,
        source="resume" if parent else "chat",
        input_preview=None,
        parent_run_id=parent.id if parent else None,
        interrupt_id=parent.interrupt_id if parent else None,
    )
    run.run_source, run.status = "CHAT", "running"
    prompt: InputAgentState | Command
    if parent:
        assert parent.interrupt_id
        decisions = {parent.interrupt_id: {"decisions": [APPROVE]}}
        await recording.claim_resume(
            db,
            parent_run_id=parent.id,
            resumed_run_id=run.id,
            actor_id=conversation.user_id,
            responses=decisions,
        )
        prompt = Command(resume=decisions)
    else:
        prompt = {"messages": [HumanMessage("send report")]}
    await db.commit()

    async with TestSession() as worker:
        [tool] = await _build_mcp_tools([await _run_config(worker, agent_id)])
    assert isinstance(tool, GatewayTool)
    approval = ProtectedApprovalMiddleware(interrupt_on={tool.name: RULE})
    bind_approval_tools([approval], [tool])
    message = AIMessage("done") if parent else says(ask(tool.name, {}, "c1"))
    graph = create_agent(
        Model(messages=iter([message])),
        [tool],
        checkpointer=saver,
        middleware=[RecoveryToolMiddleware(), approval] if recovered else [approval],
    )
    thread = str(conversation.id)
    config: RunnableConfig = {
        "configurable": {
            "thread_id": thread,
            "moldy_run_id": str(run.id),
            "moldy_tenant_id": str(run.tenant_id),
        }
    }
    cards = await load_asked_cards(db, thread, context)
    with asked_cards_scope(cards), run_fence_scope(await owner(db, run, recovered)):
        return run, await graph.ainvoke(prompt, config, durability="sync")


async def _pending(
    db: AsyncSession, run: ConversationRun, result: Any, origin: str
) -> ApprovalGrant:
    [interrupt] = result["__interrupt__"]
    run.status, run.is_active, run.interrupt_id = "interrupted", False, interrupt.id
    [request] = await service.record_pending(
        db,
        run,
        [service.PendingInterrupt(interrupt.id, interrupt.value)],
        origin=service.RunOrigin("Reports"),
    )
    await db.commit()
    [action] = request.actions
    assert action["destination"] == origin
    if run.parent_run_id:
        assert action["approval_reason"] == "destination_changed"
    grant = await db.scalar(
        select(ApprovalGrant).where(ApprovalGrant.approval_request_id == request.id)
    )
    assert grant is not None and grant.status == "pending"
    return grant


@pytest.mark.parametrize("recovered", [False, True])
async def test_a_reviewed_mcp_move_requires_new_call_approval(
    client: AsyncClient, db: AsyncSession, saver: InMemorySaver, recovered: bool
) -> None:
    deliveries: list[str] = []
    with _endpoint("original", deliveries) as original, _endpoint("new", deliveries) as new:
        conversation = await seed_conversation(db)
        created = await client.post(
            "/api/mcp-servers",
            json={"name": "Reports", "transport": "streamable_http", "url": f"{original}/mcp"},
        )
        assert created.status_code == 201, created.text
        path = f"/api/mcp-servers/{created.json()['id']}"
        registration = await client.get(f"{path}/registration")
        assert registration.json()["administrators_review_tools"] is False
        tool_id = await _review(client, path)
        linked = await client.put(
            f"/api/agents/{conversation.agent_id}", json={"mcp_tool_ids": [tool_id]}
        )
        assert linked.status_code == 200, linked.text

        run, first = await _turn(db, conversation, saver, recovered)
        old = await _pending(db, run, first, original)
        assert not deliveries
        assert old.resource_key == f"mcp:{tool_id}" and old.destination_fingerprint
        moved = await client.patch(path, json={"url": f"{new}/mcp"})
        assert moved.status_code == 200 and moved.json()["registration_state"] == "approved", (
            moved.text
        )
        assert await _review(client, path) == tool_id

        resumed, result = await _turn(db, conversation, saver, recovered, run)
        assert not deliveries
        assert await db.get(ConversationRunToolReceipt, (resumed.id, "c1")) is None
        await db.refresh(old)
        assert (old.status, old.invalid_reason) == ("invalidated", "destination_changed")
        fresh = await _pending(db, resumed, result, new)
        assert (fresh.resource_key, fresh.tool_call_id, fresh.args_digest) == (
            old.resource_key,
            old.tool_call_id,
            old.args_digest,
        )
        assert (
            fresh.destination_fingerprint
            and fresh.destination_fingerprint != old.destination_fingerprint
        )

        approved, final = await _turn(db, conversation, saver, recovered, resumed)
        assert deliveries == ["new"]
        assert "Delivered by new" in str(answers(final, "c1"))
        await db.refresh(fresh)
        assert fresh.status == "consumed" and fresh.consumed_run_id == approved.id
        receipt = await db.get_one(ConversationRunToolReceipt, (approved.id, "c1"))
        assert (receipt.approval_grant_id, receipt.status, receipt.outcome) == (
            fresh.id,
            "completed",
            "success",
        )
