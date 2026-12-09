"""LangGraph persists only the reviewed question, exact interrupt and inspected answer."""

from typing import Any
from uuid import uuid4

import pytest
from langchain.agents import create_agent
from langchain_core.messages import AIMessage, HumanMessage, ToolMessage
from langchain_core.runnables import RunnableConfig
from langgraph.checkpoint.memory import InMemorySaver
from langgraph.checkpoint.serde.types import INTERRUPT, RESUME, TASKS
from langgraph.types import Command, Interrupt, Send

from app.agent_runtime.run_secrets import reset_run_secrets, set_run_secrets
from app.conversation_gate.checkpoint import ProtectedCheckpointSaver
from app.conversation_gate.decisions import GateRejected
from app.conversation_gate.policy import GatePolicy
from app.conversation_gate.room_question_checkpoint import checked_question_channel
from tests.test_conversation_gate_model import _RecordingModel


@pytest.mark.parametrize(
    ("channel", "value"),
    [
        (TASKS, Send("tools", [{"name": "ask_user", "id": "call_1", "args": {"options": []}}])),
        (TASKS, Send("tools", [{"name": "write", "id": "call_1", "args": {"question": "Hi?"}}])),
        (INTERRUPT, [Interrupt(value={"type": "ask_user", "question": "Hi?"}, id="opaque")]),
        (INTERRUPT, [Interrupt(value={"type": "ask_user", "options": ["A"]}, id="e" * 32)]),
        (RESUME, [{"decisions": [{"type": "approve"}]}]),
        (RESUME, [{"decisions": [{"type": "respond", "message": {"nested": "answer"}}]}]),
        (RESUME, [{"decisions": [{"type": "respond", "message": "answer", "extra": "raw"}]}]),
    ],
)
async def test_other_tools_and_untyped_answer_fields_cannot_cross_the_question_saver(
    channel: str, value: object
) -> None:
    with pytest.raises(GateRejected):
        await checked_question_channel(
            GatePolicy(uuid4(), "observe", surface="room_text"), channel, value
        )


@pytest.mark.parametrize("mode", ["enforce", "off"])
async def test_ordinary_or_enforced_turn_cannot_store_question_interrupt(mode: Any) -> None:
    value = [Interrupt(value={"type": "ask_user", "question": "Hi?"}, id="e" * 32)]
    with pytest.raises(GateRejected):
        await checked_question_channel(
            GatePolicy(uuid4(), mode, surface="room_text" if mode == "enforce" else None),
            INTERRUPT,
            value,
        )


async def test_real_root_question_recovers_under_a_new_worker_and_checks_checkpoint_writes(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from app.agent_runtime.tools.room_question import room_ask_user

    # Leave room for CI scheduling while exercising actual checkpoint recovery and redaction.
    monkeypatch.setattr("app.conversation_gate.checkpoint.INSPECTION_TIMEOUT_SECONDS", 10.0)

    policy = GatePolicy(uuid4(), "observe", surface="room_text")
    thread = str(uuid4())
    config: RunnableConfig = {"configurable": {"thread_id": thread}}
    store = InMemorySaver()
    secret = "room-private-fixture-token"
    first = ProtectedCheckpointSaver(store, policy, thread_id=thread, run_id=str(uuid4()))
    model = _RecordingModel(
        responses=[
            AIMessage(
                "",
                tool_calls=[
                    {"name": "ask_user", "id": "call_safe", "args": {"question": "What next?"}}
                ],
            )
        ]
    )
    graph = create_agent(model, [room_ask_user], checkpointer=first)
    first.bind_graph(graph)
    response = await graph.ainvoke(
        {"messages": [HumanMessage("Plan a trip")]}, config, durability="sync"
    )
    [slot] = response["__interrupt__"]
    assert slot.value["question"] == "What next?"
    saved = await store.aget_tuple(config)
    assert saved
    [(task, channel, [durable])] = saved.pending_writes or []
    assert task and channel == INTERRUPT and durable == slot

    second = ProtectedCheckpointSaver(store, policy, thread_id=thread, run_id=str(uuid4()))
    reply_model = _RecordingModel(responses=[AIMessage("Done")])
    resumed = create_agent(reply_model, [room_ask_user], checkpointer=second)
    second.bind_graph(resumed)
    token = set_run_secrets({secret})
    try:
        result = await resumed.ainvoke(
            Command(
                resume={slot.id: {"decisions": [{"type": "respond", "message": f"Use {secret}"}]}}
            ),
            config,
            durability="sync",
        )
    finally:
        reset_run_secrets(token)
    assert result["messages"][-1].content == "Done"
    assert secret not in repr((store.storage, store.writes, store.blobs))
    all_writes = [
        (ch, val)
        for item in [i async for i in store.alist(config)]
        for _, ch, val in item.pending_writes or []
    ]
    assert any(ch == RESUME and "<redacted>" in str(value) for ch, value in all_writes)
    assert any(
        ch == "messages" and isinstance(value[0], ToolMessage) and "<redacted>" in value[0].content
        for ch, value in all_writes
    )


async def test_same_named_general_purpose_tool_cannot_issue_a_room_wait() -> None:
    from app.agent_runtime.tools.ask_user import ask_user

    thread = str(uuid4())
    config: RunnableConfig = {"configurable": {"thread_id": thread}}
    store = InMemorySaver()
    saver = ProtectedCheckpointSaver(
        store,
        GatePolicy(uuid4(), "off", surface="room_text"),
        thread_id=thread,
        run_id=str(uuid4()),
    )
    model = _RecordingModel(
        responses=[
            AIMessage(
                "",
                tool_calls=[
                    {
                        "name": "ask_user",
                        "id": "call_other",
                        "args": {"question": "Untrusted question?"},
                    }
                ],
            )
        ]
    )
    graph = create_agent(model, [ask_user], checkpointer=saver)
    saver.bind_graph(graph)
    with pytest.raises(GateRejected):
        await graph.ainvoke({"messages": [HumanMessage("Hi")]}, config, durability="sync")
    assert "Untrusted question?" not in repr((store.writes, store.storage, store.blobs))
