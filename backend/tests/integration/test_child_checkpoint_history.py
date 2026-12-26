"""Conversation readers follow the root branch, edited approvals follow their own graph."""

from __future__ import annotations

import asyncio
from typing import Any, Literal
from uuid import uuid4

import pytest
from langchain_core.messages import AIMessage, HumanMessage
from langchain_core.runnables import RunnableConfig
from langgraph.checkpoint.postgres.aio import AsyncPostgresSaver
from langgraph.graph import MessagesState, StateGraph
from langgraph.types import interrupt

from app.models.conversation import Conversation
from app.models.conversation_run import ConversationRun
from app.schemas.chat_resource_context import ChatResourceContextRequest, ChatResourceReference
from app.services.ag_ui_snapshot_history import load_snapshot_history
from app.services.chat_resource_context import ChatResourceContextResolver, ResourceContextScope
from app.services.conversation_run_service import transition_run
from app.tenancy.checkpoint_audit import run_configurable
from tests.authz.unit_scope_fixture import unit_context
from tests.integration.test_chat_steer_concurrency import ActiveChat, active_chat
from tests.integration.test_prepared_checkpoint_pg import pg_saver

__all__ = ["active_chat", "pg_saver"]
pytestmark = [pytest.mark.integration, pytest.mark.asyncio]

QUESTION = "첫 질문"
ANSWER = "첫 답변"
FOLLOWUP = "후속 질문"
INSTRUCTION = "하위 작업의 내부 지시"
PROGRESS = "하위 작업의 중간 답"


type Outcome = Literal["completed", "interrupted", "failed", "canceled"]


async def _delegate(chat: ActiveChat, saver: AsyncPostgresSaver, outcome: Outcome) -> str:
    started = asyncio.Event()

    async def work(state: MessagesState) -> dict[str, Any]:
        if outcome == "interrupted":
            interrupt(
                {
                    "action_requests": [{"name": "send", "args": {"to": "Kim"}}],
                    "review_configs": [{"action_name": "send", "allowed_decisions": ["approve"]}],
                }
            )
        if outcome == "failed":
            raise ValueError("child failed")
        if outcome == "canceled":
            started.set()
            await asyncio.Event().wait()
        return {"messages": [AIMessage(content="내부 완료")]}

    child = StateGraph(MessagesState)
    child.add_node("prepare", lambda state: {"messages": [AIMessage(content=PROGRESS)]})
    child.add_node("work", work)
    child.set_entry_point("prepare").add_edge("prepare", "work")
    worker = child.compile()

    async def delegate(state: MessagesState) -> dict[str, Any]:
        await worker.ainvoke({"messages": [HumanMessage(content=INSTRUCTION)]}, durability="sync")
        return {"messages": [AIMessage(content="최종 답변")]}

    root = StateGraph(MessagesState)
    root.add_node("tools", delegate).set_entry_point("tools")
    graph = root.compile(checkpointer=saver)
    context = unit_context(chat.user_id)
    config: RunnableConfig = {
        "configurable": run_configurable(str(chat.conversation_id), chat.run_id, context.tenant_id)
    }
    previous = str(uuid4())
    invocation = graph.ainvoke(
        {
            "messages": [
                HumanMessage(content=QUESTION),
                AIMessage(content=ANSWER, id=previous),
                HumanMessage(content=FOLLOWUP),
            ]
        },
        config,
        durability="sync",
    )
    slot = None
    if outcome == "failed":
        with pytest.raises(ValueError, match="child failed"):
            await invocation
    elif outcome == "canceled":
        task = asyncio.create_task(invocation)
        try:
            async with asyncio.timeout(30):
                await started.wait()
        finally:
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await task
    else:
        result = await invocation
        assert bool(result.get("__interrupt__")) == (outcome == "interrupted")
        if outcome == "interrupted":
            slot = result["__interrupt__"][0].id
    async with chat.sessions.begin() as db:
        run = await db.get_one(ConversationRun, chat.run_id, with_for_update=True)
        if outcome == "canceled":
            await transition_run(db, run, "canceling")
        await transition_run(db, run, outcome, interrupt_id=slot)
    return previous


@pytest.mark.parametrize("state", ["completed", "interrupted", "failed", "canceled"])
async def test_public_history_and_message_tools_follow_chat(
    active_chat: ActiveChat, pg_saver: AsyncPostgresSaver, state: Outcome
) -> None:
    chat = active_chat
    previous = await _delegate(chat, pg_saver, state)
    scope = unit_context(chat.user_id)
    conv_id = chat.conversation_id
    url = f"/api/conversations/{conv_id}"
    async with chat.sessions() as db:
        conv = await db.get_one(Conversation, conv_id)
        history = await load_snapshot_history(db, conv, scope)
        texts = [getattr(ref.message, "content", None) for ref in history.messages]
        expected = [QUESTION, ANSWER, FOLLOWUP]
        if state == "completed":
            expected.append("최종 답변")
        assert texts == expected
        assert not history.has_branches and not conv.active_branch_checkpoint_id

    link = await chat.client.post(f"{url}/share")
    assert link.status_code == 200, link.text
    shared = f"/api/shares/{link.json()['share_token']}"
    paths = [f"{url}/messages", shared, f"{shared}/messages"]
    if state != "interrupted":
        paths.append(f"{url}/messages?view=export")
    for path in paths:
        response = await chat.client.get(path)
        assert response.status_code == 200, response.text
        rows = response.json()["messages"]
        assert [message["content"] for message in rows] == texts, path
        assert all(message.get("branch_total") is None for message in rows)
        assert INSTRUCTION not in response.text and PROGRESS not in response.text

    feedback = await chat.client.post(
        f"/api/messages/{previous}/feedback", json={"conversation_id": str(conv_id), "rating": "up"}
    )
    assert feedback.status_code == 200, feedback.text
    assert feedback.json()["message_id"] == previous
    pinned = await chat.client.put(f"{url}/pinned-summary", json={"message_id": previous})
    assert pinned.status_code == 200, pinned.text
    assert pinned.json()["snapshot_text"] == ANSWER
    assert pinned.json()["source_status"] == "current"

    async with chat.sessions() as db:
        conv = await db.get_one(Conversation, conv_id)
        assert conv.agent_id
        resolver = ChatResourceContextResolver(
            db, ResourceContextScope(context=scope, agent_id=conv.agent_id, conversation_id=conv_id)
        )
        source = ChatResourceReference(kind="conversation", id=conv_id)
        quote = source.model_copy(update={"message_id": previous, "quote": ANSWER})
        excerpt = await resolver.resolve(ChatResourceContextRequest(resources=[quote]))
        assert excerpt.resources[0].message_role == "assistant"
        assert excerpt.resources[0].quote == ANSWER
        transcript = await resolver.resolve(ChatResourceContextRequest(resources=[source]))
        reference = transcript.resources[0]
        assert ANSWER in reference.text and FOLLOWUP in reference.text
        assert INSTRUCTION not in reference.text and PROGRESS not in reference.text
        assert reference.source_version == f"checkpoint:{history.checkpoint_id}"


async def test_switch_branch_refuses_a_child_checkpoint(
    active_chat: ActiveChat, pg_saver: AsyncPostgresSaver
) -> None:
    chat = active_chat
    await _delegate(chat, pg_saver, "interrupted")
    thread: RunnableConfig = {"configurable": {"thread_id": str(chat.conversation_id)}}
    child = next(
        saved.checkpoint["id"]
        for saved in [item async for item in pg_saver.alist(thread)]
        if saved.config.get("configurable", {}).get("checkpoint_ns", "").startswith("tools:")
    )
    response = await chat.client.post(
        f"/api/conversations/{chat.conversation_id}/messages/switch-branch",
        json={"checkpoint_id": child},
    )
    assert response.status_code == 422, response.text
    async with chat.sessions() as db:
        conv = await db.get_one(Conversation, chat.conversation_id)
        assert conv.active_branch_checkpoint_id is None
