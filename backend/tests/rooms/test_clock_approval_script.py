"""The Room approval journey uses a single real, bound clock tool."""

import pytest
from langchain_core.messages import AIMessage, BaseMessage, HumanMessage, SystemMessage, ToolMessage

from app.agent_runtime.e2e_scripted_model import (
    HITL_REJECTED_ACK_CONTENT,
    ROOM_CLOCK_APPROVAL_FINAL,
    ROOM_CLOCK_APPROVAL_MARKER,
    ROOM_CLOCK_HELD_FINAL,
    ROOM_CLOCK_HELD_MARKER,
    E2EScriptedChatModel,
)


@pytest.mark.parametrize("system_script", [False, True])
def test_clock_approval_matches_the_current_turn_and_rehydrated_call(system_script: bool) -> None:
    model = E2EScriptedChatModel().bind_tools([{"name": "current_datetime"}])
    selector = f"<rooms-acceptance-script>{ROOM_CLOCK_APPROVAL_MARKER}</rooms-acceptance-script>"
    messages: list[BaseMessage] = (
        [SystemMessage(content=selector), HumanMessage(content="오늘 날짜를 확인해 주세요.")]
        if system_script
        else [HumanMessage(content=ROOM_CLOCK_APPROVAL_MARKER)]
    )
    start = model.invoke(messages)
    assert [call["name"] for call in start.tool_calls] == ["current_datetime"]
    call = start.tool_calls[0]
    assert call["args"] == {} and call["id"] == "call_e2e_room_clock_turn_1"
    assert [c for chunk in model.stream(messages) for c in chunk.tool_calls] == [call]

    persisted = AIMessage(content="", tool_calls=[{**call, "id": "server-issued-room-call"}])
    result = ToolMessage(content="2026-12-03", tool_call_id="server-issued-room-call")
    resumed = [*messages, persisted, result]
    complete = model.invoke(resumed)
    assert complete.content == ROOM_CLOCK_APPROVAL_FINAL and not complete.tool_calls
    assert "".join(str(chunk.content) for chunk in model.stream(resumed)) == complete.content
    assert model.invoke([*messages, result]).content != ROOM_CLOCK_APPROVAL_FINAL
    assert model.invoke([*messages, start, result]).content != ROOM_CLOCK_APPROVAL_FINAL
    rejected = result.model_copy(
        update={"status": "error", "content": "User rejected the tool call"}
    )
    assert model.invoke([*messages, persisted, rejected]).content == HITL_REJECTED_ACK_CONTENT

    next_call = model.invoke([*resumed, complete, HumanMessage(content=ROOM_CLOCK_APPROVAL_MARKER)])
    assert [c["id"] for c in next_call.tool_calls] == ["call_e2e_room_clock_turn_2"]


def test_room_clock_requires_its_script_and_bound_builtin() -> None:
    model = E2EScriptedChatModel()
    unavailable = model.invoke([HumanMessage(content=ROOM_CLOCK_APPROVAL_MARKER)])
    assert not unavailable.tool_calls and unavailable.content != ROOM_CLOCK_APPROVAL_FINAL
    defined = model.bind_tools([{"name": "current_datetime"}])
    unused = defined.invoke(
        [
            SystemMessage(content=ROOM_CLOCK_APPROVAL_MARKER),
            HumanMessage(content="오늘 날짜를 확인해 주세요."),
        ]
    )
    assert not unused.tool_calls and unused.content != ROOM_CLOCK_APPROVAL_FINAL


@pytest.mark.parametrize("system_script", [True, False])
def test_held_clock_note_arrives_once_after_a_matching_successful_tool(system_script: bool) -> None:
    model = E2EScriptedChatModel().bind_tools([{"name": "current_datetime"}])
    prefix: list[BaseMessage] = (
        [
            SystemMessage(
                content=f"<rooms-acceptance-script>{ROOM_CLOCK_APPROVAL_MARKER}</rooms-acceptance-script>"
            ),
            HumanMessage(content="Please check the clock"),
        ]
        if system_script
        else [HumanMessage(content=ROOM_CLOCK_APPROVAL_MARKER)]
    )
    prior = model.invoke(prefix)
    call = prior.tool_calls[0]
    result = ToolMessage(
        content="2026-12-03", tool_call_id=str(call["id"]), name="current_datetime"
    )
    note = HumanMessage(content=ROOM_CLOCK_HELD_MARKER)
    resumed = [*prefix, prior, result, note]
    final = model.invoke(resumed)
    assert final.content == ROOM_CLOCK_HELD_FINAL and not final.tool_calls
    assert "".join(str(c.content) for c in model.stream(resumed)) == ROOM_CLOCK_HELD_FINAL

    # Both the native envelope and the single, trailing scalar note are required.
    for malformed in (
        [*resumed, note],
        [*prefix, note, prior, result, note],
        [
            *prefix,
            prior,
            result,
            HumanMessage(content=[{"type": "text", "text": ROOM_CLOCK_HELD_MARKER}]),
        ],
        [*prefix, prior, result.model_copy(update={"tool_call_id": "another"}), note],
        [*prefix, prior, result.model_copy(update={"status": "error"}), note],
        [*prefix, prior, result.model_copy(update={"name": "another_tool"}), note],
        [*prefix, AIMessage(content="", tool_calls=[call, call]), result, note],
        [
            *prefix,
            AIMessage(content="", tool_calls=[{**call, "args": {"anything": 1}}]),
            result,
            note,
        ],
        [*prefix, result, note],
        [*prefix, prior, note],
        [HumanMessage(content="ordinary unselected chat"), prior, result, note],
    ):
        response = model.invoke(malformed)
        assert response.content != ROOM_CLOCK_HELD_FINAL and not response.tool_calls
