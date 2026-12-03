"""Check the scripted provider against the exact connection wait's tool and held note."""

import pytest
from langchain_core.messages import AIMessage, BaseMessage, HumanMessage, SystemMessage, ToolMessage

from app.agent_runtime.e2e_room_connection_script import (
    ROOM_CONNECTION_FINAL,
    ROOM_CONNECTION_HELD_FINAL,
    ROOM_CONNECTION_HELD_MARKER,
    ROOM_CONNECTION_MARKER,
    ROOM_CONNECTION_SKIPPED_FINAL,
    ROOM_CONNECTION_SKIPPED_HELD_FINAL,
)
from app.agent_runtime.e2e_scripted_model import E2EScriptedChatModel
from app.agent_runtime.runtime.connection_guard_items import refusal


@pytest.mark.parametrize("agent_selected", [False, True])
def test_connection_provider_observes_exact_native_tool_result_and_note(
    agent_selected: bool,
) -> None:
    model = E2EScriptedChatModel().bind_tools([{"name": "naver_search_news"}])
    source: list[BaseMessage] = (
        [
            SystemMessage(
                content=f"<rooms-acceptance-script>{ROOM_CONNECTION_MARKER}</rooms-acceptance-script>"
            ),
            HumanMessage(content="Please check the news"),
        ]
        if agent_selected
        else [HumanMessage(content=ROOM_CONNECTION_MARKER)]
    )
    requested = model.invoke(source)
    (call,) = requested.tool_calls
    assert call["name"] == "naver_search_news" and call["args"] == {"query": "Room reports"}
    assert [c for chunk in model.stream(source) for c in chunk.tool_calls] == [call]

    # The worker assigns its own call identity when rehydrating a protected graph.
    call["id"] = "captured-news-call"
    prior = AIMessage(content="", tool_calls=[call])
    success = ToolMessage(content="17", tool_call_id="captured-news-call", name=call["name"])
    skip = refusal(call, "skipped").model_copy(update={"artifact": None})
    held = HumanMessage(content=ROOM_CONNECTION_HELD_MARKER)
    for result, expected, expected_held in (
        (success, ROOM_CONNECTION_FINAL, ROOM_CONNECTION_HELD_FINAL),
        (skip, ROOM_CONNECTION_SKIPPED_FINAL, ROOM_CONNECTION_SKIPPED_HELD_FINAL),
    ):
        transcript = [*source, prior, result]
        assert model.invoke(transcript).content == expected
        response = model.invoke([*transcript, held])
        assert response.content == expected_held and not response.tool_calls
        assert "".join(str(c.content) for c in model.stream([*transcript, held])) == expected_held


def test_connection_provider_declines_malformed_transcripts() -> None:
    model = E2EScriptedChatModel().bind_tools([{"name": "naver_search_news"}])
    source = HumanMessage(content=ROOM_CONNECTION_MARKER)
    held = HumanMessage(content=ROOM_CONNECTION_HELD_MARKER)
    prior = model.invoke([source])
    (call,) = prior.tool_calls
    success = ToolMessage(name=call["name"], tool_call_id=str(call["id"]), content="17")
    skip = refusal(call, "skipped").model_copy(update={"artifact": None})

    for broken in (
        [source, prior, held],
        [source, success, held],
        [source, prior, success, held, held],
        [source, prior, success, HumanMessage(content=[{"type": "text", "text": held.content}])],
        [source, AIMessage(content="", tool_calls=[call, call]), success, held],
        [
            source,
            AIMessage(content="", tool_calls=[{**call, "args": {"query": "different"}}]),
            success,
            held,
        ],
        [source, prior, success.model_copy(update={"content": "18"}), held],
        [source, prior, success.model_copy(update={"name": "other_tool"}), held],
        [source, prior, success.model_copy(update={"tool_call_id": "unrelated"}), held],
        [source, prior, skip.model_copy(update={"status": "success"}), held],
        [source, prior, refusal(call, "cancelled").model_copy(update={"artifact": None}), held],
        [source, prior, skip.model_copy(update={"artifact": {"value": 17}}), held],
        [HumanMessage(content="other task"), prior, success, held],
    ):
        response = model.invoke(broken)
        assert response.content not in (
            ROOM_CONNECTION_SKIPPED_HELD_FINAL,
            ROOM_CONNECTION_HELD_FINAL,
        )
        assert not response.tool_calls
    assert not E2EScriptedChatModel().invoke([source]).tool_calls
