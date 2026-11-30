from __future__ import annotations

import asyncio
from typing import Any
from uuid import uuid4

import pytest
from deepagents import create_deep_agent
from langchain.agents.middleware import AgentMiddleware
from langchain_core.language_models.fake_chat_models import FakeMessagesListChatModel
from langchain_core.messages import AIMessage, BaseMessage, HumanMessage, RemoveMessage, ToolMessage
from langchain_core.runnables import RunnableConfig
from langchain_core.tools import tool
from langgraph.checkpoint.memory import InMemorySaver
from sqlalchemy.ext.asyncio import AsyncSession

from app.agent_runtime import chat_steer_middleware as steer
from app.agent_runtime.ag_ui_v1 import AgUiV1Projector
from app.agent_runtime.chat_steer_checkpoint import confirmed_steer_ids
from app.agent_runtime.langgraph_stream_ingestion import iter_ingested_protocol_events
from app.authz.conversation_scope import require_conversation_agent_id
from app.models.conversation import Conversation
from app.models.conversation_run_steer import ConversationRunSteer
from app.services import conversation_run_service
from app.services.conversation_run_steers import CONVERSATION_STEERS, admit_steer
from app.services.conversation_steer_history import restore_legacy_steers
from app.tenancy.checkpoint_audit import run_configurable
from tests.authz.unit_scope_fixture import unit_context
from tests.conftest import TEST_USER_ID
from tests.feature_setting_helpers import company_default_on
from tests.integration._seed import seed_conversation_with_agent
from tests.sqlite_test_engine import TestSession


async def test_two_inflight_steers_are_delivered_in_order_and_survive_compaction(
    db: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    company_default_on(monkeypatch)
    monkeypatch.setattr(steer, "tenant_session", lambda _: TestSession())
    context = unit_context(TEST_USER_ID)
    conversation_id = await seed_conversation_with_agent()
    conversation = await db.get(Conversation, conversation_id)
    assert conversation is not None
    run = await conversation_run_service.create_run(
        db,
        conversation_id=conversation_id,
        agent_id=require_conversation_agent_id(conversation),
        context=context,
        source="chat",
        input_preview="find suppliers",
    )
    await conversation_run_service.transition_run(db, run, "running", worker_instance_id="test")
    await db.commit()
    started = asyncio.Event()
    finish = asyncio.Event()
    inputs: list[list[BaseMessage]] = []
    tool_calls: list[str] = []

    class InspectModel(FakeMessagesListChatModel):
        def bind_tools(self, tools: Any, **kwargs: Any) -> InspectModel:
            return self

        def _generate(self, messages: list[BaseMessage], *args: Any, **kwargs: Any) -> Any:
            inputs.append([m for m in messages if m.type != "system"])
            return super()._generate(messages, *args, **kwargs)

    @tool
    async def find_suppliers() -> str:
        """Return the suppliers after the test has accepted both steers."""
        tool_calls.append("find_suppliers")
        started.set()
        await asyncio.wait_for(finish.wait(), 20)
        return "public supplier sources"

    saver = InMemorySaver()
    model = InspectModel(
        responses=[
            AIMessage(
                content="", tool_calls=[{"id": "call-1", "name": "find_suppliers", "args": {}}]
            ),
            AIMessage(content="done"),
        ]
    )
    graph = create_deep_agent(
        model=model,
        tools=[find_suppliers],
        middleware=[steer.RunSteerMiddleware(CONVERSATION_STEERS)],
        checkpointer=saver,
    )
    config: RunnableConfig = {
        "configurable": run_configurable(str(conversation_id), run.id, context.tenant_id)
    }
    task = asyncio.create_task(
        graph.ainvoke({"messages": [HumanMessage(content="find suppliers")]}, config)
    )
    try:
        await asyncio.wait_for(started.wait(), 20)
        admissions = []
        for text in ("use Korean sources", "prioritize public suppliers"):
            row = await admit_steer(
                db,
                conversation_id=conversation_id,
                run_id=run.id,
                context=context,
                client_request_id=uuid4(),
                text=text,
            )
            admissions.append(row)
        await db.commit()
        assert all(row.status == "pending" for row in admissions)
        finish.set()
        await asyncio.wait_for(task, 20)
    finally:
        if not task.done():
            task.cancel()
        await asyncio.gather(task, return_exceptions=True)

    assert [[m.type for m in call] for call in inputs] == [
        ["human"],
        ["human", "ai", "tool", "human", "human"],
    ]
    assert [m.content for m in inputs[1][-3:]] == [
        "public supplier sources",
        "use Korean sources",
        "prioritize public suppliers",
    ]
    assert tool_calls == ["find_suppliers"]
    ids = [row.id for row in admissions]
    assert [m.id for m in inputs[1][-2:]] == [steer.steer_message_id(i) for i in ids]
    assert await confirmed_steer_ids(
        conversation_id,
        run.id,
        ids,
        saver=saver,
        tenant_id=context.tenant_id,
    ) == set(ids)
    marker = {steer.STEER_INPUT_MARKER: True, "existing": "kept"}
    saved = [message.model_copy(update={"response_metadata": marker}) for message in inputs[1][-2:]]
    private = HumanMessage(
        content="private child instruction", id=str(uuid4()), response_metadata=marker
    )
    restored = await restore_legacy_steers(
        db, conversation, context, [*inputs[1][:-2], *saved, private]
    )
    assert restored[-1] is private
    assert restored[-2].response_metadata["existing"] == "kept"
    assert all(
        message.response_metadata[steer.STEER_POSITION]["message_id"] == inputs[1][1].id
        for message in restored[-3:-1]
    )
    for row in admissions:
        await db.refresh(row)
        assert row.status == "applied" and row.applied_at is not None
    # Reopen the saved graph after dropping the previous model context. Removing
    # message bodies must not remove the independent durable delivery receipts.
    await graph.aupdate_state(
        config,
        {"messages": [RemoveMessage(id=steer.steer_message_id(i)) for i in ids]},
    )
    fresh = create_deep_agent(
        model=InspectModel(responses=[AIMessage(content="reopened")]),
        middleware=[steer.RunSteerMiddleware(CONVERSATION_STEERS)],
        checkpointer=saver,
    )
    await fresh.ainvoke({"messages": [HumanMessage(content="resume work")]}, config)
    assert not {m.id for m in inputs[-1]}.intersection(steer.steer_message_id(i) for i in ids)
    assert await confirmed_steer_ids(
        conversation_id,
        run.id,
        ids,
        saver=saver,
        tenant_id=context.tenant_id,
    ) == set(ids)


async def test_an_instruction_sent_during_the_final_answer_is_applied_in_the_same_run(
    db: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    company_default_on(monkeypatch)
    monkeypatch.setattr(steer, "tenant_session", lambda _: TestSession())
    context = unit_context(TEST_USER_ID)
    conversation_id = await seed_conversation_with_agent()
    conversation = await db.get(Conversation, conversation_id)
    assert conversation is not None
    run = await conversation_run_service.create_run(
        db,
        conversation_id=conversation_id,
        agent_id=require_conversation_agent_id(conversation),
        context=context,
        source="chat",
        input_preview="summarize",
    )
    await conversation_run_service.transition_run(db, run, "running", worker_instance_id="test")
    await db.commit()
    inputs: list[list[BaseMessage]] = []
    admitted: list[Any] = []

    class AnsweringModel(FakeMessagesListChatModel):
        def bind_tools(self, tools: Any, **kwargs: Any) -> AnsweringModel:
            return self

        async def _agenerate(self, messages: list[BaseMessage], *args: Any, **kwargs: Any) -> Any:
            inputs.append([m for m in messages if m.type != "system"])
            if len(inputs) == 1:
                # The user writes while the first answer is still being produced.
                async with TestSession() as other:
                    row = await admit_steer(
                        other,
                        conversation_id=conversation_id,
                        run_id=run.id,
                        context=context,
                        client_request_id=uuid4(),
                        text="표로 정리해줘",
                    )
                    await other.commit()
                    admitted.append(row.id)
            return self._generate(messages, *args, **kwargs)

    checked: list[str] = []

    class OutputCheck(AgentMiddleware[steer.RunSteerState]):
        """Stands for moderation, call limits and redaction: they act on every answer."""

        def after_model(self, state: Any, runtime: Any) -> None:
            checked.append(str(state["messages"][-1].content))

    saver = InMemorySaver()
    graph = create_deep_agent(
        model=AnsweringModel(
            responses=[AIMessage(content="요약입니다."), AIMessage(content="표입니다.")]
        ),
        middleware=[OutputCheck(), steer.RunSteerMiddleware(CONVERSATION_STEERS)],
        checkpointer=saver,
    )
    config: RunnableConfig = {
        "configurable": run_configurable(str(conversation_id), run.id, context.tenant_id)
    }

    projector = AgUiV1Projector(thread_id=str(conversation_id), run_id=str(run.id))
    frames = []
    async for item in iter_ingested_protocol_events(
        graph,
        {"messages": [HumanMessage(content="요약해줘")]},
        dict(config),
        run_id=str(run.id),
        thread_id=str(conversation_id),
    ):
        frames.extend(projector.project(item.event))
    result = (await graph.aget_state(config)).values
    assert [(frame.role, frame.name) for frame in frames if frame.type == "TEXT_MESSAGE_START"] == [
        ("assistant", None),
        ("user", "moldy_steer"),
        ("assistant", None),
    ]

    assert result["messages"][2].response_metadata[steer.STEER_POSITION] == {
        "message_id": result["messages"][1].id,
        "offset": len("요약입니다."),
    }
    # The first answer stays; the instruction follows it and gets its own answer.
    assert [(m.type, m.content) for m in result["messages"]] == [
        ("human", "요약해줘"),
        ("ai", "요약입니다."),
        ("human", "표로 정리해줘"),
        ("ai", "표입니다."),
    ]
    assert [[m.content for m in call] for call in inputs] == [
        ["요약해줘"],
        ["요약해줘", "요약입니다.", "표로 정리해줘"],
    ]
    # Going back to the model must not let the first answer skip the other checks.
    assert checked == ["요약입니다.", "표입니다."]
    assert result["messages"][2].id == steer.steer_message_id(admitted[0])
    assert await confirmed_steer_ids(
        conversation_id, run.id, admitted, saver=saver, tenant_id=context.tenant_id
    ) == set(admitted)
    async with TestSession() as check:
        row = await check.get(ConversationRunSteer, admitted[0])
        assert row is not None and row.status == "applied"


def test_directives_wait_for_all_sibling_tool_results() -> None:
    calls = AIMessage(
        content="",
        tool_calls=[
            {"id": "one", "name": "search", "args": {}},
            {"id": "two", "name": "search", "args": {}},
        ],
    )
    first = ToolMessage(content="a", tool_call_id="one")
    second = ToolMessage(content="b", tool_call_id="two")
    assert not steer.tool_results_complete([calls])
    assert not steer.tool_results_complete([calls, second])
    assert steer.tool_results_complete([calls, second, first])
