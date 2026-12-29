"""Answers of the Gemini API and of OpenAI's Responses API, whole or streamed."""

from __future__ import annotations

import json
from collections.abc import Iterator, Sequence
from contextlib import contextmanager
from typing import Any, cast

import httpx
import httpx2
import pytest
from langchain_core.language_models import BaseChatModel
from langchain_google_genai import ChatGoogleGenerativeAI

from tests.authz.lease_provider_wire import one_wire_for_both_paths

SIGNATURE = "ZmFrZS10aGlua2luZy1zaWduYXR1cmU="
PHONE_RESPONSE = "resp_0376798455daa3e16d3061cf7660da97cc230167925ac073e4"
"""An ID whose digits read as private data, as a few of the real ones do."""


def _sse(events: Sequence[dict[str, Any]], *, named: bool) -> dict[str, Any]:
    body = "".join(
        (f"event: {event['type']}\n" if named else "") + f"data: {json.dumps(event)}\n\n"
        for event in events
    )
    return {"headers": {"content-type": "text/event-stream"}, "text": body}


class GeminiWire:
    """Answer each request with the next list of parts and keep the request bodies."""

    provider = "google"

    def __init__(self, *answers: Sequence[dict[str, Any]]) -> None:
        self.answers = answers
        self.requests: list[dict[str, Any]] = []

    @staticmethod
    def thought() -> dict[str, Any]:
        return {"text": "생각하는 중", "thought": True}

    @staticmethod
    def text(value: str) -> dict[str, Any]:
        return {"text": value}

    @staticmethod
    def call(name: str, args: dict[str, Any], ident: str = "") -> dict[str, Any]:
        named = {"id": ident} if ident else {}
        return {
            "functionCall": {"name": name, "args": args, **named},
            "thoughtSignature": SIGNATURE,
        }

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(json.loads(request.content))
        parts = self.answers[len(self.requests) - 1]
        usage = {"promptTokenCount": 7, "candidatesTokenCount": 3, "totalTokenCount": 10}

        def answer(parts: Sequence[dict[str, Any]], **ending: str) -> dict[str, Any]:
            candidate = {"content": {"role": "model", "parts": list(parts)}, "index": 0, **ending}
            return {"candidates": [candidate], "usageMetadata": usage, "responseId": "r"}

        if "streamGenerateContent" not in request.url.path:
            return httpx.Response(200, json=answer(parts, finishReason="STOP"))
        events = [*(answer([part]) for part in parts), answer([], finishReason="STOP")]
        return httpx.Response(200, **_sse(events, named=False))


class ResponsesWire:
    """Answer each request with the next list of output items and keep the request bodies."""

    provider = "openai"

    def __init__(
        self, *answers: Sequence[dict[str, Any]], ident: str = "resp_0abcdefabcdefabcdef"
    ) -> None:
        self.answers = answers
        self.ident = ident
        self.requests: list[dict[str, Any]] = []

    @staticmethod
    def thought() -> dict[str, Any]:
        return {"type": "reasoning", "id": "rs_0a", "summary": [], "encrypted_content": SIGNATURE}

    @staticmethod
    def text(value: str) -> dict[str, Any]:
        content = [{"type": "output_text", "text": value, "annotations": []}]
        return {
            "type": "message",
            "id": "msg_0a",
            "role": "assistant",
            "status": "completed",
            "content": content,
        }

    @staticmethod
    def call(name: str, args: dict[str, Any], ident: str = "call_0a") -> dict[str, Any]:
        arguments = json.dumps(args)
        return {
            "type": "function_call",
            "id": "fc_0a",
            "call_id": ident,
            "name": name,
            "arguments": arguments,
            "status": "completed",
        }

    def __call__(self, request: httpx2.Request) -> httpx2.Response:
        assert request.url.path.endswith("/responses")
        body = json.loads(request.content)
        self.requests.append(body)
        output = list(self.answers[len(self.requests) - 1])
        usage = {
            "input_tokens": 7,
            "input_tokens_details": {"cached_tokens": 0, "cache_write_tokens": 0},
            "output_tokens": 3,
            "output_tokens_details": {"reasoning_tokens": 0},
            "total_tokens": 10,
        }
        response = {
            "id": f"{self.ident}{len(self.requests):02x}",
            "object": "response",
            "created_at": 1,
            "model": body["model"],
            "status": "completed",
            "output": output,
            "usage": usage,
            "parallel_tool_calls": True,
            "tool_choice": "auto",
            "tools": [],
        }
        if not body.get("stream"):
            return httpx2.Response(200, json=response)
        started = {**response, "status": "in_progress", "output": [], "usage": None}
        events: list[dict[str, Any]] = [{"type": "response.created", "response": started}]
        for index, item in enumerate(output):
            opening = {**item, "content": []} if item["type"] == "message" else item
            place = {"output_index": index, "item_id": item["id"]}
            events.append({"type": "response.output_item.added", "item": opening, **place})
            if item["type"] == "message":
                [part] = item["content"]
                events.append(
                    {
                        "type": "response.output_text.delta",
                        "delta": part["text"],
                        "content_index": 0,
                        "logprobs": [],
                        **place,
                    }
                )
            events.append({"type": "response.output_item.done", "item": item, **place})
        events.append({"type": "response.completed", "response": response})
        numbered = [{**event, "sequence_number": n} for n, event in enumerate(events)]
        return httpx2.Response(200, **_sse(numbered, named=True))


@contextmanager
def answered_by(
    monkeypatch: pytest.MonkeyPatch, wire: GeminiWire | ResponsesWire
) -> Iterator[None]:
    """Let ``wire`` answer the chat's own model and the leased one."""
    with one_wire_for_both_paths(monkeypatch, cast(Any, wire)):
        yield


def connect(model: BaseChatModel, wire: GeminiWire | ResponsesWire) -> BaseChatModel:
    """Google's own client has no seam of ours."""
    if isinstance(model, ChatGoogleGenerativeAI):
        assert model.client is not None
        client = model.client._api_client
        client._async_httpx_client = httpx.AsyncClient(
            transport=httpx.MockTransport(cast(Any, wire))
        )
        client._use_aiohttp = lambda: False
    return model
