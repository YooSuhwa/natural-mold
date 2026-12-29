"""Stand-ins for the model and for agentgateway's part of a paid evaluation's send."""

from __future__ import annotations

import json
from collections.abc import Awaitable, Callable, Coroutine, Mapping
from types import ModuleType, SimpleNamespace
from typing import Any
from uuid import uuid4

import httpx
import pytest
from sqlalchemy import select

from app.agent_runtime import lease_owned_model_client
from app.config import settings
from app.llm_authz import server
from app.llm_authz.contract import (
    GATEWAY,
    KEY,
    MODEL,
    PATH,
    REASON,
    TOKEN_HEADERS,
    UPSTREAM,
    VERDICT,
)
from app.llm_gateway.attempts import Limits
from app.llm_gateway.contracts import CallSpec, NullLedger, Route
from app.llm_gateway.guard import GatewayGuard, usage_of
from app.models.execution_contract import Attempt
from app.skills.intake.evaluation_send import CALLER
from tests.sqlite_test_engine import TestSession

GATEWAY_URL = "http://gateway.example.test"

type ModelServer = Callable[[httpx.Request], Awaitable[httpx.Response]]


def answering(answer: Callable[[list[tuple[str, str]]], Awaitable[Any]]) -> Callable[..., Any]:
    """A model for ``transports.chat_model`` that answers on the guard of the reserved attempt."""

    def chat_model(guard: GatewayGuard, **_: Any) -> Any:
        async def ainvoke(messages: list[tuple[str, str]]) -> Any:
            return await guard.send(lambda: answer(messages), measure=usage_of)

        async def aclose() -> None: ...

        return SimpleNamespace(model=SimpleNamespace(ainvoke=ainvoke), aclose=aclose)

    return chat_model


def unrecorded_guard(route: Mapping[str, Any], *, seconds: float = 30) -> GatewayGuard:
    """Send a quoted route straight to its provider, without an attempt to record it on."""
    to = Route(route["provider"], route["model_name"], "synthetic", base_url=route["base_url"])
    spec, once = CallSpec(CALLER, uuid4()), Limits(per_route=1, total=1)
    return GatewayGuard.of(spec, to, NullLedger(), limits=once, seconds=seconds)


def send_through(
    monkeypatch: pytest.MonkeyPatch,
    handler: Callable[[ModuleType], Callable[[Any], Awaitable[Any]]],
) -> None:
    """Answer the model SDKs in place of the network. ``handler`` gets their HTTP library."""
    monkeypatch.setattr(
        lease_owned_model_client,
        "_new_async_transport",
        lambda lib: lib.MockTransport(handler(lib)),
    )


async def purposes(db: Any) -> set[str | None]:
    """What each attempt says it was for. A send around LLM Gateway leaves nothing here."""
    return set(await db.scalars(select(Attempt.purpose)))


class LocalGateway:
    """Ask the real authorization server for the key, then call a stand-in for the model.

    ``authz`` is None while that server is down. ``test_reserved_send_agentgateway.py`` holds the
    answers to a failure against agentgateway itself.
    """

    def __init__(
        self, monkeypatch: pytest.MonkeyPatch, model: ModelServer, maker: Any = TestSession
    ) -> None:
        monkeypatch.setattr(settings, "llm_gateway_transport", "agentgateway")
        monkeypatch.setattr(settings, "llm_agentgateway_url", GATEWAY_URL)
        monkeypatch.setattr(settings, "llm_authz_token_secret", "t" * 32)
        monkeypatch.setattr(settings, "llm_authz_gateway_secret", "g" * 32)
        self.model = model
        self.authz: httpx.ASGITransport | None = httpx.ASGITransport(server.create_app(maker=maker))
        self.verdicts: list[str] = []

    def handler(self, lib: ModuleType = httpx) -> Callable[[Any], Coroutine[Any, Any, Any]]:
        async def send(request: Any) -> Any:
            assert str(request.url).startswith(GATEWAY_URL + "/")
            answer = await self._send(request)
            return lib.Response(
                answer.status_code, headers=answer.headers.raw, content=answer.content
            )

        return send

    async def _send(self, request: Any) -> httpx.Response:
        prefix, _, path = request.url.path.removeprefix("/").partition("/")
        name, scheme = TOKEN_HEADERS[prefix]
        asked = {
            GATEWAY: settings.llm_authz_gateway_secret,
            PATH: request.url.path,
            MODEL: json.loads(request.content)["model"],
            name: request.headers[name],
        }
        if self.authz is None:
            return httpx.Response(503, text="authorization failed")
        async with httpx.AsyncClient(transport=self.authz, base_url="http://authz.test") as client:
            verdict = await client.post(f"/authorize/{prefix}", headers=asked)
        self.verdicts.append(verdict.headers.get(REASON, verdict.headers[VERDICT]))
        if verdict.is_error:
            return verdict
        hidden = {name, "host", "content-length"}
        headers = {key: value for key, value in request.headers.items() if key not in hidden}
        headers[name] = scheme + verdict.headers[KEY]
        host = {"openai": "https://api.openai.com/", "anthropic": "https://api.anthropic.com/"}
        sent = httpx.Request("POST", host[prefix] + path, headers=headers, content=request.content)
        try:
            answer = await self.model(sent)
        except httpx.ConnectError:
            answer = httpx.Response(503, text="connection refused")
        except httpx.TransportError:
            answer = httpx.Response(503, text="upstream call failed")
        answer.headers[UPSTREAM] = "1"
        return answer
