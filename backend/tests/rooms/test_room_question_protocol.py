"""Exercise the physical Room journal with real Deep Agents interrupt and resume events."""

from uuid import uuid4

import pytest
from langchain_core.messages import AIMessage, HumanMessage
from langgraph.checkpoint.memory import InMemorySaver
from langgraph.types import Command

from app.agent_runtime.langgraph_streaming import stream_agent_response_langgraph
from app.agent_runtime.protocol_events import stored_protocol_event
from app.agent_runtime.runtime_agent_builder import build_agent
from app.agent_runtime.tools.room_question import room_ask_user
from app.conversation_gate.decisions import GateReason, GateRejected
from app.conversation_gate.native_delivery import NativeOutputGate
from app.conversation_gate.policy import GatePolicy
from app.schemas.conversation_gate import GateMode
from app.services.conversation_run_interrupts import interrupt_id_from_events
from tests.test_conversation_gate_model import _RecordingModel


@pytest.mark.parametrize("mode", ["off", "observe"])
@pytest.mark.parametrize("choice", [False, True], ids=["free-text", "single-choice"])
async def test_private_question_roundtrip_records_only_real_interrupt_id(
    mode: GateMode, choice: bool
) -> None:
    policy = GatePolicy(uuid4(), mode, surface="room_text", output_hold="complete")
    thread_id = str(uuid4())
    config = {"configurable": {"thread_id": thread_id}}
    question, answer = "Which private room label?", "Synthetic private answer"
    args: dict[str, str | list[str]] = {"question": question}
    options = ["Synthetic alternative", answer] if choice else []
    if choice:
        args["options"] = options
    model = _RecordingModel(
        responses=[
            AIMessage(
                id="ask",
                content="",
                tool_calls=[{"id": "ask-1", "name": "ask_user", "args": args}],
            ),
            AIMessage(id="end", content="All set"),
        ]
    )
    graph = build_agent(model, [room_ask_user], "Ask", checkpointer=InMemorySaver())

    async def stream(value: dict | Command) -> tuple[list[dict], str]:
        trace = []
        errors = []
        wire = "".join(
            [
                chunk
                async for chunk in stream_agent_response_langgraph(
                    graph,
                    value,
                    config,
                    run_id=str(uuid4()),
                    output_policy=policy,
                    room_controls_enabled=True,
                    trace_sink=trace,
                    error_sink=errors,
                )
            ]
        )
        assert not errors
        for capture in (wire, repr(trace)):
            assert all(value not in capture for value in [question, answer, *options])
        return trace, wire

    trace, _ = await stream({"messages": [HumanMessage(id="source", content="Request")]})
    (paused,) = (await graph.aget_state(config)).interrupts
    assert paused.value == {"type": "ask_user", **args}
    assert interrupt_id_from_events(trace) == paused.id
    assert [row["data"] for row in trace if row["method"] == "input.requested"] == [
        {"interrupt_id": paused.id, "payload": {"type": "ask_user"}, "namespace": []}
    ]
    assert trace[-1]["data"] == {"event": "interrupted"}
    resumed, wire = await stream(
        Command(resume={paused.id: {"decisions": [{"type": "respond", "message": answer}]}})
    )
    assert resumed[-1]["data"] == {"event": "completed"}
    assert "All set" in wire
    assert not any(row["method"] == "tools" for row in [*trace, *resumed])


@pytest.mark.parametrize(
    ("mode", "payload"),
    [
        ("enforce", {"type": "ask_user", "question": "text", "options": []}),
        ("off", {"type": "ask_user", "question": "text", "options": ["unexpected"]}),
        ("off", {"type": "other", "question": "text", "options": []}),
        ("observe", {"type": "ask_user", "question": "text", "options": [], "unknown": True}),
    ],
)
async def test_forbidden_private_slot_cannot_become_a_wait(mode: GateMode, payload: dict) -> None:
    thread, run = str(uuid4()), str(uuid4())
    policy = GatePolicy(uuid4(), mode, surface="room_text")
    gate = NativeOutputGate(
        policy, thread_id=thread, run_id=run, room_tools=frozenset({"ask_user"})
    )
    with pytest.raises(GateRejected) as failure:
        await gate.project(
            stored_protocol_event(
                thread_id=thread,
                run_id=run,
                seq=1,
                method="values",
                data={"__interrupt__": [{"id": uuid4().hex, "value": payload}]},
            )
        )
    assert failure.value.reason == GateReason.UNSUPPORTED_FIELD


@pytest.mark.parametrize("legacy", [True, False], ids=["v4", "same-name-unregistered-tool"])
async def test_private_question_requires_new_admission_and_registered_tool(legacy: bool) -> None:
    from app.agent_runtime.tools.ask_user import ask_user

    policy = GatePolicy(uuid4(), "off", surface="room_text", output_hold="complete")
    model = _RecordingModel(
        responses=[
            AIMessage(
                content="",
                tool_calls=[
                    {"id": "ask-1", "name": "ask_user", "args": {"question": "Private question?"}}
                ],
            )
        ]
    )
    graph = build_agent(
        model, [room_ask_user if legacy else ask_user], "Ask", checkpointer=InMemorySaver()
    )
    trace = []
    errors = []
    wire = "".join(
        [
            chunk
            async for chunk in stream_agent_response_langgraph(
                graph,
                {"messages": [HumanMessage(id="source", content="Request")]},
                {"configurable": {"thread_id": str(uuid4())}},
                run_id=str(uuid4()),
                output_policy=policy,
                room_controls_enabled=not legacy,
                trace_sink=trace,
                error_sink=errors,
            )
        ]
    )
    assert errors and "Private question?" not in wire and "Private question?" not in repr(trace)
    assert not any(row["method"] == "input.requested" for row in trace)
    assert trace[-2]["data"]["event"] == "failed"
    assert trace[-1]["method"] == "error"
    assert trace[-1]["data"]["code"] == GateReason.UNSUPPORTED_FIELD.value
