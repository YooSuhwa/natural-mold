"""Claude gets thinking back only behind the content it was written after."""

from __future__ import annotations

import threading
from collections.abc import Iterator
from typing import Any

import pytest
from langchain.agents.middleware import ModelRequest, ModelResponse
from langchain_anthropic import ChatAnthropic
from langchain_core.language_models.fake_chat_models import FakeListChatModel
from langchain_core.messages import (
    AIMessage,
    AnyMessage,
    HumanMessage,
    SystemMessage,
    ToolMessage,
)
from langchain_core.tools import tool
from pydantic import SecretStr

from app.agent_runtime.protocol_redaction import redact_protocol_data
from app.agent_runtime.runtime import kept_thinking
from app.agent_runtime.runtime.tool_result_boundary import ToolResultBoundary
from app.schemas.conversation_graph_input import THINKING_PREFIX

CLAUDE = ChatAnthropic(model_name="claude-opus-5", api_key=SecretStr("k"), timeout=None, stop=None)
FORMS = {
    "sent": {"type": "thinking", "thinking": "단위부터", "signature": "s"},
    "redacted": {"type": "redacted_thinking", "data": "d"},
    "streamed": {"type": "reasoning", "reasoning": "단위부터", "extras": {"signature": "s"}},
    "wrapped": {
        "type": "non_standard",
        "value": {"type": "redacted_thinking", "data": "d"},
    },
}


@tool
def look_up(topic: str) -> str:
    """찾기"""
    return topic


def _request(*messages: AnyMessage, **changed: Any) -> ModelRequest:
    values: dict[str, Any] = {
        "model": CLAUDE,
        "tools": [look_up],
        "system_message": SystemMessage("규칙"),
        "messages": list(messages),
    }
    return ModelRequest(**(values | changed))


def _answer(request: ModelRequest, answer: AIMessage) -> tuple[ModelRequest, AIMessage]:
    """What the provider is sent for ``request`` and the answer that the chat stores."""
    sent = []

    def model(final: ModelRequest) -> ModelResponse:
        sent.append(final)
        return ModelResponse(result=[answer])

    response = ToolResultBoundary().wrap_model_call(request, model)
    return sent[0], response.result[0]


def _chat(thought: dict[str, Any]) -> list[AnyMessage]:
    """A question that took a tool call, answered with a thought before each step."""
    call = {"name": "look_up", "args": {"topic": "매출"}, "id": "c1", "type": "tool_call"}
    messages: list[AnyMessage] = [HumanMessage("매출은?", id="q1")]
    messages.append(
        _answer(_request(*messages), AIMessage([thought], tool_calls=[call], id="a1"))[1]
    )
    messages.append(ToolMessage("12억", tool_call_id="c1", id="r1"))
    text = {"type": "text", "text": "12억입니다"}
    messages.append(_answer(_request(*messages), AIMessage([thought, text], id="a2"))[1])
    return [*messages, HumanMessage("단위는?", id="q2")]


def _thinking(request: ModelRequest) -> list[bool]:
    return [kept_thinking.thinks(item) for item in request.messages if isinstance(item, AIMessage)]


def _sent(request: ModelRequest) -> ModelRequest:
    return _answer(request, AIMessage("백만 원"))[0]


@pytest.mark.parametrize("form", FORMS)
def test_an_unchanged_chat_keeps_its_thinking(form: str) -> None:
    messages = _chat(FORMS[form])

    sent = _sent(_request(*messages))

    assert _thinking(sent) == [True, True]
    assert sent.messages[1] is messages[1] and sent.messages[3] is messages[3]


@pytest.mark.parametrize("form", FORMS)
@pytest.mark.parametrize("changed", ["tools", "system", "question"])
def test_thinking_behind_a_change_is_left_out(form: str, changed: str) -> None:
    messages = _chat(FORMS[form])
    stored = [message.model_dump() for message in messages]
    request = {
        "tools": _request(*messages, tools=[]),
        "system": _request(*messages, system_message=SystemMessage("새 규칙")),
        "question": _request(HumanMessage("비용은?", id="q1"), *messages[1:]),
    }[changed]

    sent = _sent(request)

    assert _thinking(sent) == [False, False]
    assert sent.messages[1].content == []
    assert sent.messages[3].content == [{"type": "text", "text": "12억입니다"}]
    assert [message.model_dump() for message in messages] == stored


def test_only_what_stands_behind_the_change_loses_its_thinking() -> None:
    messages = _chat(FORMS["sent"])
    messages[2] = ToolMessage("13억", tool_call_id="c1", id="r1")

    assert _thinking(_sent(_request(*messages))) == [True, False]


def test_an_answer_is_never_sent_behind_a_thought_it_did_not_follow() -> None:
    """The newest answer decides: Claude refuses it when the thought before it is missing."""
    messages = _chat(FORMS["sent"])
    del messages[1].response_metadata[THINKING_PREFIX]
    sent, third = _answer(_request(*messages), AIMessage([FORMS["sent"]], id="a3"))
    assert _thinking(sent) == [False, False]

    follow = _sent(_request(*messages, third, HumanMessage("고마워", id="q3")))

    assert _thinking(follow) == [False, False, True]


def test_a_cache_mark_is_not_a_change() -> None:
    messages = _chat(FORMS["sent"])
    mark = {"cache_control": {"type": "ephemeral"}}
    marked = look_up.model_copy(update={"extras": mark})
    request = _request(
        HumanMessage([{"type": "text", "text": "매출은?", **mark}], id="q1"),
        *messages[1:],
        tools=[marked],
        system_message=SystemMessage([{"type": "text", "text": "규칙", **mark}]),
    )

    assert _thinking(_sent(request)) == [True, True]


def test_another_library_version_is_a_change(monkeypatch: pytest.MonkeyPatch) -> None:
    messages = _chat(FORMS["sent"])
    monkeypatch.setattr(kept_thinking, "_WRITER", "langchain-anthropic 0")

    assert _thinking(_sent(_request(*messages))) == [False, False]


def test_an_answer_stored_without_a_digest_loses_its_thinking() -> None:
    old = AIMessage([FORMS["sent"], {"type": "text", "text": "12억"}], id="a1")
    request = _request(HumanMessage("매출은?", id="q1"), old, HumanMessage("단위는?", id="q2"))

    assert _sent(request).messages[1].content == [{"type": "text", "text": "12억"}]


def test_what_an_answer_said_before_it_thought_again_counts() -> None:
    said = {"type": "text", "text": "찾아볼게요"}
    question = HumanMessage("매출은?", id="q1")
    _, answer = _answer(_request(question), AIMessage([FORMS["sent"], said, FORMS["sent"]], id="a"))
    masked = answer.model_copy(
        update={"content": [FORMS["sent"], {**said, "text": "[가림]"}, FORMS["sent"]]}
    )

    assert _thinking(_sent(_request(question, answer))) == [True]
    assert _thinking(_sent(_request(question, masked))) == [False]


def test_a_digest_that_is_already_stored_still_fits(monkeypatch: pytest.MonkeyPatch) -> None:
    """Another way to write the same chat drops the thinking of every chat that is stored."""
    monkeypatch.setattr(kept_thinking, "_WRITER", "langchain-anthropic 1")
    topic = {"type": "object", "properties": {"topic": {"type": "string"}}}
    picture = {"type": "base64", "media_type": "image/png", "data": "iVBORw0KGgo="}
    args = {"topic": "매출", "n": 1.5, "ok": True, "x": None, "l": [], "d": {}}
    request = _request(
        HumanMessage(
            [{"type": "text", "text": '"매출"은?\n\ud83d'}, {"type": "image", "source": picture}],
            id="q1",
        ),
        AIMessage(
            [FORMS["sent"]],
            tool_calls=[{"name": "look_up", "args": args, "id": "c1", "type": "tool_call"}],
        ),
        ToolMessage("12억", tool_call_id="c1"),
        tools=[{"name": "look_up", "description": "찾기", "input_schema": topic}],
    )

    said = {"type": "text", "text": "찾아볼게요"}
    answer = ModelResponse(result=[AIMessage([said, FORMS["sent"]])])
    (stored,) = kept_thinking.stamped(answer, request, None).result

    assert stored.response_metadata[THINKING_PREFIX]["own"] == (
        "8ad5abf6fc9fcbd63df53d8ec3e54037af65ee2d3ec3db532120cb56df05f66d"
    )


@pytest.mark.parametrize("thought_before", [False, True])
async def test_a_chat_is_read_once_and_off_the_event_loop(
    monkeypatch: pytest.MonkeyPatch, thought_before: bool
) -> None:
    messages = _chat(FORMS["sent"]) if thought_before else [HumanMessage("매출은?", id="q1")]
    _, expected = _answer(_request(*messages), AIMessage([FORMS["sent"]]))
    readers = []
    read = kept_thinking._prefixes

    def watched(request: ModelRequest) -> Iterator[str]:
        readers.append(threading.current_thread())
        return read(request)

    async def model(_: ModelRequest) -> ModelResponse:
        return ModelResponse(result=[AIMessage([FORMS["sent"]])])

    monkeypatch.setattr(kept_thinking, "_prefixes", watched)
    response = await ToolResultBoundary().awrap_model_call(_request(*messages), model)

    assert response.result[0].response_metadata == expected.response_metadata
    assert len(readers) == 1 and readers[0] is not threading.main_thread()


def test_other_models_are_left_alone() -> None:
    other = FakeListChatModel(responses=["x"])
    old = AIMessage([FORMS["streamed"]], id="a1")
    request = _request(HumanMessage("q", id="q1"), old, model=other)
    answer = AIMessage([FORMS["streamed"]])

    sent, stored = _answer(request, answer)

    assert sent.messages[1] is old and stored is answer


def test_the_digest_is_added_to_a_copy_of_the_answer() -> None:
    answer = AIMessage([FORMS["sent"]], response_metadata={"stop_reason": "end_turn"})

    _, stored = _answer(_request(HumanMessage("q", id="q1")), answer)

    assert answer.response_metadata == {"stop_reason": "end_turn"}
    assert set(stored.response_metadata) == {"stop_reason", THINKING_PREFIX}
    assert "매출" not in str(stored.response_metadata[THINKING_PREFIX])


def test_no_event_or_snapshot_carries_the_digest() -> None:
    _, stored = _answer(_request(HumanMessage("q", id="q1")), AIMessage([FORMS["sent"]]))

    shown = redact_protocol_data("values", {"messages": [stored.model_dump()]})

    assert THINKING_PREFIX in str(stored.model_dump())
    assert THINKING_PREFIX not in str(shown)
