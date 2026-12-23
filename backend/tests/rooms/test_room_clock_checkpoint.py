"""Run the configured Room clock through native approval, denial and checkpoint recovery."""

from collections.abc import Mapping
from dataclasses import replace
from typing import Any
from uuid import uuid4

import pytest
from deepagents import create_deep_agent
from deepagents.backends import StateBackend
from langchain.agents import create_agent
from langchain.agents.middleware.human_in_the_loop import InterruptOnConfig
from langchain_core.messages import AIMessage, HumanMessage, ToolMessage
from langchain_core.runnables import RunnableConfig
from langgraph.checkpoint.memory import InMemorySaver
from langgraph.checkpoint.serde.types import INTERRUPT, RESUME, TASKS
from langgraph.types import Command, Interrupt, Send

from app.agent_runtime.langgraph_streaming import stream_agent_response_langgraph
from app.agent_runtime.room_clock_approval import RoomClockTool
from app.agent_runtime.runtime.connection_guard_order import GuardedApprovalMiddleware
from app.agent_runtime.runtime_agent_builder import _with_moldy_deepagents_compatibility
from app.agent_runtime.tool_factory import _build_current_datetime_tool
from app.conversation_gate.checkpoint import ProtectedCheckpointSaver
from app.conversation_gate.decisions import GateRejected
from app.conversation_gate.policy import CompanyMinimum, GatePolicy
from app.conversation_gate.room_approval_checkpoint import (
    checked_clock_channel,
    checked_room_approval_payload,
    checked_room_approval_protocol,
    checked_room_clock_result,
    clock_checkpoint_enabled,
)
from app.schemas.conversation_gate import GateMode
from app.services.conversation_run_interrupts import interrupt_id_from_events
from tests.test_conversation_gate_model import _RecordingModel

_CALL_ID = "call_e2e_room_clock_turn_1"
_CLOCK_CALL = {"name": "current_datetime", "args": {}, "id": _CALL_ID}


def _graph(
    store: InMemorySaver,
    policy: GatePolicy,
    thread: str,
    response: AIMessage,
    *,
    deep: bool = False,
    run_id: str | None = None,
) -> Any:
    saver = ProtectedCheckpointSaver(store, policy, thread_id=thread, run_id=run_id or str(uuid4()))
    model = _RecordingModel(responses=[response])
    tools = [_build_current_datetime_tool(RoomClockTool)]
    approvals: dict[str, bool | InterruptOnConfig] = {
        "current_datetime": {"allowed_decisions": ["approve", "reject"]}
    }
    graph: Any
    if deep:
        backend = StateBackend()
        middleware = _with_moldy_deepagents_compatibility(None, backend=backend, permissions=None)
        graph = create_deep_agent(
            model,
            tools,
            interrupt_on=approvals,
            checkpointer=saver,
            backend=backend,
            middleware=middleware,
        )
        assert any(
            edge.source == "TodoListMiddleware.after_model" and edge.target == "tools"
            for edge in graph.get_graph().edges
        )
    else:
        graph = create_agent(
            model,
            tools,
            middleware=[GuardedApprovalMiddleware(interrupt_on=approvals)],
            checkpointer=saver,
        )
    assert not clock_checkpoint_enabled(graph, policy)
    graph._moldy_room_datetime_approval = True
    saver.bind_graph(graph)
    return graph.bind(durability="sync")


@pytest.mark.parametrize("deep", [False, True], ids=["guarded", "deepagents"])
@pytest.mark.parametrize("decision", ["approve", "reject"])
@pytest.mark.parametrize("mode", ["off", "observe"])
async def test_builtin_clock_resumes_the_exact_durable_approval(
    decision: str, deep: bool, mode: GateMode
) -> None:
    policy = GatePolicy(uuid4(), mode, surface="room_text", output_hold="complete")
    thread = str(uuid4())
    config: RunnableConfig = {"configurable": {"thread_id": thread}}
    store = InMemorySaver()
    graph = _graph(store, policy, thread, AIMessage("", tool_calls=[_CLOCK_CALL]), deep=deep)

    async def stream(compiled: Any, value: dict | Command) -> tuple[list[dict], str]:
        trace = []
        errors = []
        wire = "".join(
            [
                chunk
                async for chunk in stream_agent_response_langgraph(
                    compiled,
                    value,
                    dict(config),
                    run_id=str(uuid4()),
                    trace_sink=trace,
                    error_sink=errors,
                    output_policy=policy,
                    room_controls_enabled=True,
                )
            ]
        )
        if errors:
            raise errors[0].error
        return trace, wire

    initial_events, _ = await stream(graph, {"messages": [HumanMessage("What time is it?")]})
    [slot] = (await graph.aget_state(config)).interrupts
    assert interrupt_id_from_events(initial_events) == slot.id
    assert initial_events[-1]["data"] == {"event": "interrupted"}
    saved = await store.aget_tuple(config)
    assert saved and saved.pending_writes
    assert [(channel, value) for _, channel, value in saved.pending_writes] == [(INTERRUPT, [slot])]
    payload = checked_room_approval_payload(policy, slot.value)
    assert payload["action_requests"][0]["name"] == "current_datetime"
    envelope = {
        "namespace": [],
        "interrupt_id": slot.id,
        "payload": {**payload, "interrupt_id": slot.id},
    }
    with pytest.raises(GateRejected):
        checked_room_approval_protocol(
            policy, {**envelope, "interrupt_id": uuid4().hex}, namespace=[]
        )
    with pytest.raises(GateRejected):
        checked_room_approval_protocol(policy, envelope, namespace=["subagent"])
    with pytest.raises(GateRejected):
        checked_room_approval_payload(policy, {**payload, "description": "private"})

    restarted = _graph(store, policy, thread, AIMessage("Done"), deep=deep)
    final_events, wire = await stream(
        restarted, Command(resume={slot.id: {"decisions": [{"type": decision}]}})
    )
    assert final_events[-1]["data"] == {"event": "completed"}
    assert not any(e["method"] == "tools" for e in [*initial_events, *final_events])
    assert "Done" in wire
    assert "now_iso" not in wire and "now_iso" not in repr(final_events)
    final = (await restarted.aget_state(config)).values
    assert not final.get("__interrupt__")
    assert final["messages"][-1].content == "Done"
    [result] = [m for m in final["messages"] if isinstance(m, ToolMessage)]
    assert result.tool_call_id == _CALL_ID
    assert result.status == ("success" if decision == "approve" else "error")
    assert result.content == await checked_room_clock_result(
        policy, result.content, direction="egress", call_id=_CALL_ID
    )
    writes = [
        (key, value)
        async for item in store.alist(config)
        for _, key, value in item.pending_writes or []
    ]
    dispatched = [value for key, value in writes if key == TASKS and isinstance(value, Send)]
    assert len(dispatched) == int(decision == "approve")
    assert (RESUME, [{"decisions": [{"type": decision}]}]) in writes


@pytest.mark.parametrize(
    ("key", "value"),
    [
        (TASKS, Send("unknown_tool", [_CLOCK_CALL])),
        (TASKS, Send("tools", [{**_CLOCK_CALL, "args": {"timezone": "raw field"}}])),
        (TASKS, Send("tools", [_CLOCK_CALL, _CLOCK_CALL])),
        (TASKS, Send("tools", [{**_CLOCK_CALL, "id": "unsafe\nidentifier"}])),
        (
            INTERRUPT,
            [Interrupt(value={"action_requests": [{"name": "current_datetime"}]}, id="a" * 32)],
        ),
        (RESUME, [{"decisions": [{"type": "reject", "message": "raw reason"}]}]),
        (RESUME, [{"decisions": [{"type": "edit"}]}]),
        ("hitl_edited_tool_calls", {"current_datetime": {}}),
    ],
)
async def test_clock_rejects_unreviewed_channel_shapes(key: str, value: object) -> None:
    policy = GatePolicy(uuid4(), "off", surface="room_text")
    with pytest.raises(GateRejected):
        await checked_clock_channel(policy, key, value)


@pytest.mark.parametrize(
    "overrides",
    [
        {"surface": None},
        {"mode": "enforce"},
        {"required_detector": "kr_model"},
        {"prohibit_original": True},
        {"minimums": (CompanyMinimum("egress", ("common",), None, "redact"),)},
    ],
)
async def test_clock_refuses_policies_without_this_exception(overrides: Mapping[str, Any]) -> None:
    policy = replace(GatePolicy(uuid4(), "observe", surface="room_text"), **overrides)
    with pytest.raises(GateRejected):
        await checked_clock_channel(policy, TASKS, Send("tools", [_CLOCK_CALL]))


async def test_clock_result_must_match_all_fields_from_the_real_builtin() -> None:
    policy = GatePolicy(uuid4(), "off", surface="room_text")
    actual = await _build_current_datetime_tool().ainvoke({})
    assert await checked_room_clock_result(policy, actual, direction="egress") == actual
    with pytest.raises(GateRejected):
        await checked_room_clock_result(
            policy, actual[:-1] + ', "extra": "private"}', direction="egress"
        )


def test_clock_requires_the_registered_room_tool_even_with_the_approval_graph_marker() -> None:
    policy = GatePolicy(uuid4(), "off", surface="room_text")
    graph: Any = create_agent(
        _RecordingModel(responses=[AIMessage("Done")]),
        [_build_current_datetime_tool()],
        middleware=[GuardedApprovalMiddleware(interrupt_on={"current_datetime": True})],
    )
    graph._moldy_room_datetime_approval = True
    assert not clock_checkpoint_enabled(graph, policy)


async def test_tightened_policy_refuses_a_previously_valid_pending_clock() -> None:
    thread = str(uuid4())
    config: RunnableConfig = {"configurable": {"thread_id": thread}}
    store = InMemorySaver()
    policy = GatePolicy(uuid4(), "off", surface="room_text")
    original = _graph(store, policy, thread, AIMessage("", tool_calls=[_CLOCK_CALL]))
    first = await original.ainvoke({"messages": [HumanMessage("Time?")]}, config)
    [slot] = first["__interrupt__"]
    tightened = _graph(store, replace(policy, mode="enforce"), thread, AIMessage("Finished"))
    with pytest.raises(GateRejected):
        await tightened.ainvoke(
            Command(resume={slot.id: {"decisions": [{"type": "approve"}]}}), config
        )
    saved = await store.aget_tuple(config)
    assert saved and saved.pending_writes and saved.pending_writes[0][1:] == (INTERRUPT, [slot])
    async for item in store.alist(config):
        assert not any(
            channel == TASKS and isinstance(value, Send)
            for _, channel, value in item.pending_writes or []
        )


async def test_final_todo_can_only_dispatch_the_reviewed_call() -> None:
    thread = str(uuid4())
    config: RunnableConfig = {"configurable": {"thread_id": thread}}
    store = InMemorySaver()
    policy = GatePolicy(uuid4(), "off", surface="room_text")
    graph = _graph(store, policy, thread, AIMessage("", tool_calls=[_CLOCK_CALL]), deep=True)
    state = await graph.ainvoke({"messages": [HumanMessage("Time?")]}, config)
    [slot] = state["__interrupt__"]
    saved = await store.aget_tuple(config)
    assert saved and saved.pending_writes
    for key, value, task_path in (
        (INTERRUPT, [slot], "~__pregel_pull, TodoListMiddleware.after_model"),
        (
            RESUME,
            [{"decisions": [{"type": "approve"}]}],
            "~__pregel_pull, TodoListMiddleware.after_model",
        ),
        ("hitl_edited_tool_calls", {}, "~__pregel_pull, TodoListMiddleware.after_model"),
        (TASKS, Send("tools", [_CLOCK_CALL]), "~__pregel_pull, model"),
    ):
        with pytest.raises(GateRejected):
            await graph.checkpointer.aput_writes(
                saved.config, [(key, value)], str(uuid4()), task_path
            )
    after = await store.aget_tuple(config)
    assert after and after.pending_writes == saved.pending_writes
