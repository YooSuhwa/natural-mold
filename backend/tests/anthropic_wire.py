"""Answers of the Anthropic Messages API, whole or streamed, for a direct Claude connection."""

from __future__ import annotations

import json
from collections.abc import Iterator, Sequence
from contextlib import contextmanager
from typing import Any

import httpx2
import langchain_anthropic.chat_models as anthropic_models
import pytest

from app.agent_runtime import lease_owned_model_client as owned_module
from app.agent_runtime.model_factory import clear_model_cache

SIGNATURE = "fake-thinking-signature"
THINKING = {"type": "thinking", "thinking": "", "signature": SIGNATURE}
"""Claude Sonnet 5 and later think although the request does not ask for it, and by default they
return the block without its text.
"""
REDACTED = {"type": "redacted_thinking", "data": SIGNATURE}


def text(value: str) -> dict[str, Any]:
    return {"type": "text", "text": value}


def tool_use(name: str, args: dict[str, Any], ident: str = "toolu_01Aa") -> dict[str, Any]:
    return {"type": "tool_use", "id": ident, "name": name, "input": args}


class AnthropicWire:
    """Answer each request with the next list of blocks and keep the request bodies."""

    def __init__(self, *answers: Sequence[dict[str, Any]]) -> None:
        self.answers = answers
        self.requests: list[dict[str, Any]] = []

    def __call__(self, request: httpx2.Request) -> httpx2.Response:
        assert request.url.path == "/v1/messages"
        body = json.loads(request.content)
        assert request.content.count(b'"cache_control"') <= 4, "Claude refuses a fifth cache mark"
        self.requests.append(body)
        blocks = self.answers[len(self.requests) - 1]
        called = any(block["type"] == "tool_use" for block in blocks)
        reason = "tool_use" if called else "end_turn"
        message = {
            "id": f"msg_0{len(self.requests)}",
            "type": "message",
            "role": "assistant",
            "model": body["model"],
            "content": list(blocks),
            "stop_reason": reason,
            "stop_sequence": None,
            "usage": {
                "input_tokens": 7,
                "output_tokens": 3,
                "cache_creation_input_tokens": 5,
                "cache_read_input_tokens": 2,
            },
        }
        if not body.get("stream"):
            return httpx2.Response(200, json=message)
        return httpx2.Response(
            200,
            headers={"content-type": "text/event-stream"},
            text="".join(
                f"event: {event['type']}\ndata: {json.dumps(event)}\n\n"
                for event in _events(message, blocks, reason)
            ),
        )


@contextmanager
def direct_claude(monkeypatch: pytest.MonkeyPatch, wire: AnthropicWire) -> Iterator[None]:
    """Let ``wire`` answer the chat's own model and the leased one."""
    transport = httpx2.MockTransport(wire)
    monkeypatch.setattr(
        anthropic_models,
        "_get_default_async_httpx_client",
        lambda *, base_url, **_: httpx2.AsyncClient(transport=transport, base_url=base_url),
    )
    monkeypatch.setattr(owned_module, "_new_async_transport", lambda _: transport)
    clear_model_cache()
    try:
        yield
    finally:
        clear_model_cache()


def _events(
    message: dict[str, Any], blocks: Sequence[dict[str, Any]], reason: str
) -> list[dict[str, Any]]:
    start = {**message, "content": [], "stop_reason": None}
    events: list[dict[str, Any]] = [{"type": "message_start", "message": start}]
    for index, block in enumerate(blocks):
        opening, deltas = block, []
        if block["type"] == "text":
            opening = text("")
            deltas = [{"type": "text_delta", "text": block["text"]}]
        elif block["type"] == "thinking":
            opening = {"type": "thinking", "thinking": "", "signature": ""}
            deltas = [
                {"type": "thinking_delta", "thinking": block["thinking"]},
                {"type": "signature_delta", "signature": block["signature"]},
            ]
        elif block["type"] == "tool_use":
            opening = {**block, "input": {}}
            deltas = [{"type": "input_json_delta", "partial_json": json.dumps(block["input"])}]
        events.append({"type": "content_block_start", "index": index, "content_block": opening})
        events += [{"type": "content_block_delta", "index": index, "delta": d} for d in deltas]
        events.append({"type": "content_block_stop", "index": index})
    ending = {"stop_reason": reason, "stop_sequence": None}
    events.append({"type": "message_delta", "delta": ending, "usage": {"output_tokens": 3}})
    return [*events, {"type": "message_stop"}]
