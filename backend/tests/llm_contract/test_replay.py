"""Replay what the gateway answered through the model of each path to a provider."""

from __future__ import annotations

import json
from collections.abc import AsyncIterator
from functools import reduce
from operator import add
from typing import Any

import httpx2
import openai
import pytest
from langchain_core.messages import AIMessage, convert_to_messages
from langchain_core.utils.json import parse_partial_json

from app.agent_runtime.run_error_codes import run_error_code
from app.agent_runtime.runtime.model_refusal import refusal_in_message
from app.agent_runtime.runtime.models import _is_retryable_model_error
from app.agent_runtime.stream_retry_policy import PartialModelStreamError
from scripts.record_llm_contract import DONE
from tests.authz.lease_provider_wire import model_for, one_wire_for_both_paths
from tests.llm_contract.conftest import RECORD_AGAIN
from tests.llm_contract.recordings import EVERY, RECORDED

BASE_URL = "https://gateway.example.test/v1"
ANSWERS = {
    "answer": "stop",
    "stream": "stop",
    "after_tool_result": "stop",
    "thinking": "stop",
    "ignored_settings": "stop",
    "cut_answer": "length",
    "cut_tool_call": "length",
    "cut_tool_call_stream": "length",
    "one_tool_call": "tool_calls",
    "two_tool_calls": "tool_calls",
    "refusal": "content_filter",
}
STREAMS = [name for name in ANSWERS if EVERY[name]["request"]["stream"]]
REJECTED = ["over_limit", "unknown_model"]
BROKEN = {"dropped_connection": openai.APIConnectionError, "error_in_stream": openai.APIError}
every_path = pytest.mark.parametrize(
    "leased", [False, True, "gateway"], ids=["chat", "leased", "gateway"]
)


async def _stream(events: list[Any], order: list[str]) -> AsyncIterator[bytes]:
    for event in events:
        data = event if event == DONE else json.dumps(event, ensure_ascii=False)
        order.append("sent")
        yield f"data: {data}\n\n".encode()
    if events[-1] != DONE:
        raise httpx2.RemoteProtocolError("peer closed connection without sending complete body")


async def ask(
    name: str,
    leased: bool | str,
    monkeypatch: pytest.MonkeyPatch,
    order: list[str] | None = None,
    *,
    choice: str | None = None,
) -> list[AIMessage]:
    """Make the product send the recorded request, and return the pieces it made of the answer.

    The agent has a temperature saved. Claude Sonnet 5.5 takes none, so no request may hold it.
    ``order`` notes each event that the gateway sent and each piece of text that arrived.
    ``choice`` is what the product asks its model for when the recorded request holds another one.
    """
    recording = EVERY[name]
    request, answer, sent = recording["request"], recording["response"], []
    order = [] if order is None else order

    def respond(received: httpx2.Request) -> httpx2.Response:
        sent.append((str(received.url), json.loads(received.content)))
        if isinstance(answer, dict):
            return httpx2.Response(recording["status"], json=answer)
        headers = {"content-type": "text/event-stream"}
        return httpx2.Response(recording["status"], headers=headers, content=_stream(answer, order))

    settings = {"max_tokens": request["max_completion_tokens"]}
    if request["model"] == "claude-sonnet-5-5":
        settings |= {"temperature": 0.7, "top_p": 0.5}
    model_name, messages = request["model"], convert_to_messages(request["messages"])
    with one_wire_for_both_paths(monkeypatch, respond):
        async with model_for(
            leased, "openai_compatible", BASE_URL, model_name, **settings
        ) as model:
            if "tools" in request:
                choice = choice or request.get("tool_choice")
                asked = model.bind_tools(request["tools"], tool_choice=choice)
            else:
                asked = model
            try:
                if not request["stream"]:
                    return [await asked.ainvoke(messages)]
                pieces = []
                async for piece in asked.astream(messages):
                    pieces.append(piece)
                    if piece.text:
                        order.append("arrived")
                return pieces
            finally:
                assert sent == [(f"{BASE_URL}/chat/completions", request)], (
                    "제품이 보낸 요청이 녹화할 때와 다릅니다. 바꾼 것이 맞으면 녹화본의 request를 "
                    f"고치고 다시 녹화하세요: {RECORD_AGAIN} {name}"
                )


def said(name: str) -> tuple[str, dict[str, Any]]:
    """Read the text and the usage of a recording without the product."""
    answer = EVERY[name]["response"]
    if isinstance(answer, dict):
        return answer["choices"][0]["message"]["content"], answer["usage"]
    events = [event for event in answer if event != DONE]
    text = "".join(event["choices"][0]["delta"].get("content") or "" for event in events)
    [usage] = [event["usage"] for event in events if "usage" in event]
    return text, usage


def called(name: str) -> list[list[str]]:
    """Read the id, the name and the whole arguments of each tool call without the product."""
    answer = EVERY[name]["response"]
    events = [answer] if isinstance(answer, dict) else [event for event in answer if event != DONE]
    calls: dict[int, list[str]] = {}
    for choice in (event["choices"][0] for event in events):
        for piece in (choice.get("message") or choice["delta"]).get("tool_calls") or []:
            tool = piece["function"]
            call = calls.setdefault(piece["index"], [piece.get("id"), tool.get("name"), ""])
            call[2] += tool["arguments"]
    return list(calls.values())


def test_every_recording_is_replayed() -> None:
    assert sorted([*ANSWERS, *REJECTED, *BROKEN]) == sorted(EVERY)


@every_path
@pytest.mark.parametrize(("name", "finish"), ANSWERS.items())
async def test_an_answer_keeps_its_text_tokens_and_reason_to_stop(
    name: str, finish: str, leased: bool | str, monkeypatch: pytest.MonkeyPatch
) -> None:
    pieces = await ask(name, leased, monkeypatch)
    text, usage = said(name)

    message = reduce(add, pieces)
    assert message.text == text
    assert message.response_metadata["finish_reason"] == finish
    assert message.response_metadata["model_name"] == "claude-sonnet-5-5"
    assert message.usage_metadata["input_tokens"] == usage["prompt_tokens"] > 0
    assert message.usage_metadata["output_tokens"] == usage["completion_tokens"] > 0


@every_path
@pytest.mark.parametrize("name", STREAMS)
async def test_a_stream_ends_with_its_price(
    name: str, leased: bool | str, monkeypatch: pytest.MonkeyPatch
) -> None:
    message = reduce(add, await ask(name, leased, monkeypatch))

    price = said(name)[1]["cost"]
    assert message.usage_metadata["moldy_cost_usd_e8"] == round(price * 10**8) > 0


@every_path
async def test_a_stream_arrives_piece_by_piece(
    leased: bool | str, monkeypatch: pytest.MonkeyPatch
) -> None:
    order: list[str] = []
    await ask("stream", leased, monkeypatch, order)

    assert order.count("arrived") > 1
    assert "sent" in order[order.index("arrived") :], "답이 모두 끝난 뒤에야 첫 글자가 왔습니다"


@every_path
@pytest.mark.parametrize(("name", "calls"), [("one_tool_call", 1), ("two_tool_calls", 2)])
async def test_tool_calls_arrive_whole_and_apart(
    name: str, calls: int, leased: bool | str, monkeypatch: pytest.MonkeyPatch
) -> None:
    message = reduce(add, await ask(name, leased, monkeypatch))

    recorded = called(name)
    assert len(recorded) == calls
    assert [[call["id"], call["name"], call["args"]] for call in message.tool_calls] == [
        [call_id, tool, json.loads(arguments)] for call_id, tool, arguments in recorded
    ]
    assert not message.invalid_tool_calls


@every_path
@pytest.mark.parametrize("name", ["cut_tool_call", "cut_tool_call_stream"])
async def test_only_the_reason_to_stop_tells_that_a_tool_call_was_cut(
    name: str, leased: bool | str, monkeypatch: pytest.MonkeyPatch
) -> None:
    message = reduce(add, await ask(name, leased, monkeypatch))

    [call], [[call_id, tool, arguments]] = message.tool_calls, called(name)
    assert [call["id"], call["name"]] == [call_id, tool]
    assert call["args"] == parse_partial_json(arguments)
    needed = RECORDED[name]["request"]["tools"][0]["function"]["parameters"]["required"]
    assert set() < set(call["args"]) < set(needed)
    assert message.response_metadata["finish_reason"] == "length"


@every_path
async def test_a_forced_tool_is_sent_as_optional_and_can_be_left_out(
    leased: bool | str, monkeypatch: pytest.MonkeyPatch
) -> None:
    pieces = await ask("ignored_settings", leased, monkeypatch, choice="find_meeting")
    message = reduce(add, pieces)

    assert message.text and not message.tool_calls


@every_path
@pytest.mark.parametrize("name", REJECTED)
async def test_a_rejected_request_fails_without_another_try(
    name: str, leased: bool | str, monkeypatch: pytest.MonkeyPatch
) -> None:
    with pytest.raises(openai.BadRequestError) as caught:
        await ask(name, leased, monkeypatch)

    assert caught.value.body == EVERY[name]["response"]["error"]
    assert not _is_retryable_model_error(caught.value)
    assert run_error_code(caught.value, "stream_error") == "provider_invalid_request"


@every_path
@pytest.mark.parametrize(("name", "error"), BROKEN.items())
async def test_a_broken_stream_never_passes_for_an_answer(
    name: str, error: type[Exception], leased: bool | str, monkeypatch: pytest.MonkeyPatch
) -> None:
    with pytest.raises(PartialModelStreamError if leased == "gateway" else error):
        await ask(name, leased, monkeypatch)


@every_path
async def test_a_refusal_is_told_from_an_answer(
    leased: bool | str, monkeypatch: pytest.MonkeyPatch
) -> None:
    refused = refusal_in_message(reduce(add, await ask("refusal", leased, monkeypatch)))

    assert refused is not None and refused.kind == "content_filter"
    answered = refusal_in_message(reduce(add, await ask("stream", leased, monkeypatch)))
    assert answered is None
