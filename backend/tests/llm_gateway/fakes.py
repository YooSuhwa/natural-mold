"""A provider over fake HTTP: each send takes the next answer of a script."""

from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncIterator, Callable
from types import ModuleType
from typing import Any, cast
from uuid import UUID, uuid4

import pytest

from app.agent_runtime import lease_owned_model_client as owned
from app.llm_gateway.contracts import (
    CallSpec,
    Failure,
    Ledger,
    NullLedger,
    Outcome,
    Route,
    RouteCall,
    Ticket,
)
from app.llm_gateway.guard import GatewayGuard
from app.llm_gateway.transports import direct

SPEC = CallSpec("chat", UUID(int=1), UUID(int=2), UUID(int=3))
URLS = {
    "openai": "https://openai.example.test/v1",
    "anthropic": "https://anthropic.example.test",
    "google": "https://google.example.test",
}
MODELS = {"openai": "gpt-4o-mini", "anthropic": "claude-sonnet-4-6", "google": "gemini-2.5-flash"}


def _openai(text: str) -> dict[str, Any]:
    message = {"role": "assistant", "content": text}
    return {
        "id": "c",
        "object": "chat.completion",
        "created": 1,
        "model": "gpt-4o-mini",
        "choices": [{"index": 0, "finish_reason": "stop", "message": message}],
        "usage": {"prompt_tokens": 10, "completion_tokens": 4, "total_tokens": 14},
    }


def _anthropic(text: str) -> dict[str, Any]:
    return {
        "id": "m",
        "type": "message",
        "role": "assistant",
        "model": "claude-sonnet-4-6",
        "content": [{"type": "text", "text": text}],
        "stop_reason": "end_turn",
        "stop_sequence": None,
        "usage": {"input_tokens": 10, "output_tokens": 4},
    }


def _google(text: str) -> dict[str, Any]:
    content = {"role": "model", "parts": [{"text": text}]}
    return {
        "candidates": [{"content": content, "finishReason": "STOP", "index": 0}],
        "usageMetadata": {
            "promptTokenCount": 10,
            "candidatesTokenCount": 4,
            "totalTokenCount": 14,
        },
    }


ANSWERS: dict[str, Callable[[str], dict[str, Any]]] = {
    "openai": _openai,
    "anthropic": _anthropic,
    "google": _google,
}


def frame(text: str | None = None, **delta: Any) -> dict[str, Any]:
    piece = {"role": "assistant", **delta} | ({} if text is None else {"content": text})
    return {
        "id": "c",
        "object": "chat.completion.chunk",
        "created": 1,
        "model": "gpt-4o-mini",
        "choices": [{"index": 0, "delta": piece, "finish_reason": None}],
    }


class Cut(Exception):
    """The connection breaks here."""


class Hang(Exception):
    """The provider stops answering here."""


class Provider:
    """``script`` holds a status, an answer or a list of stream events for each send."""

    def __init__(self, *script: Any, headers: dict[str, str] | None = None) -> None:
        self.script = list(script)
        self.headers = headers or {}
        self.sent: list[tuple[str, dict[str, Any], dict[str, str]]] = []
        self.reached = asyncio.Event()

    @property
    def hosts(self) -> list[str]:
        return [host for host, _, _ in self.sent]

    def install(self, monkeypatch: pytest.MonkeyPatch) -> Provider:
        monkeypatch.setattr(
            owned, "_new_async_transport", lambda lib: lib.MockTransport(self.answer(lib))
        )
        return self

    def answer(self, lib: ModuleType) -> Callable[[Any], Any]:
        def respond(request: Any) -> Any:
            body = json.loads(request.content)
            self.sent.append((request.url.host, body, dict(request.headers)))
            step = self.script.pop(0) if len(self.script) > 1 else self.script[0]
            if step is Cut:
                raise lib.RemoteProtocolError("peer closed connection", request=request)
            if isinstance(step, type) and issubclass(step, Exception):
                raise cast(Any, step)("broken", request=request)
            if isinstance(step, tuple):
                status, error = step
                return lib.Response(status, headers=self.headers, json={"error": error})
            if isinstance(step, int):
                error = {"message": "busy", "type": "overloaded_error", "status": "UNAVAILABLE"}
                return lib.Response(step, headers=self.headers, json={"error": error})
            if isinstance(step, str):
                provider = request.url.host.split(".")[0]
                return lib.Response(200, headers=self.headers, json=ANSWERS[provider](step))
            headers = {"content-type": "text/event-stream"}
            return lib.Response(
                200, headers=headers, content=self._events(cast(list[Any], step), lib)
            )

        return respond

    async def _events(self, events: list[Any], lib: ModuleType) -> AsyncIterator[bytes]:
        for event in events:
            if event is Cut:
                raise lib.RemoteProtocolError("peer closed connection")
            if event is Hang:
                self.reached.set()
                await asyncio.Event().wait()
            data = event if isinstance(event, str) else json.dumps(event)
            yield f"data: {data}\n\n".encode()


class Notes(NullLedger):
    """Keep what the guard reported about each send."""

    def __init__(self) -> None:
        self.opened: list[tuple[str, int, int]] = []
        self.closed: list[Outcome] = []
        self.finished = asyncio.Event()
        self.abandoned: list[Failure] = []

    async def open(self, call: RouteCall) -> Ticket:
        self.opened.append((call.route.provider, call.sends, call.logical.sends))
        return await super().open(call)

    async def close(self, call: RouteCall, ticket: Ticket, outcome: Outcome) -> None:
        self.closed.append(outcome)
        self.finished.set()

    async def abandon(self, call: RouteCall, failure: Failure) -> None:
        self.abandoned.append(failure)


async def no_wait(_: float) -> None:
    return None


def route(provider: str = "openai", **values: Any) -> Route:
    values.setdefault("base_url", URLS[provider])
    values.setdefault("model_id", uuid4())
    return Route(provider, MODELS[provider], "key-" + provider, **values)


def model(
    provider: str = "openai",
    ledger: Ledger | None = None,
    *,
    spec: CallSpec = SPEC,
    route_: Route | None = None,
    params: dict[str, Any] | None = None,
    **guard: Any,
) -> Any:
    guard.setdefault("sleep", no_wait)
    ready = GatewayGuard.of(spec, route_ or route(provider), ledger or NullLedger(), **guard)
    return direct.chat_model(ready, **(params or {})).model
