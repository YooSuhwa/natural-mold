"""Every send through agentgateway carries a token of its own and never the provider's key."""

from __future__ import annotations

from dataclasses import replace
from typing import Any

import pytest

from app.config import settings
from app.llm_gateway.contracts import NullLedger, Route, RouteCall, Ticket
from app.llm_gateway.guard import GatewayGuard
from app.llm_gateway.transports import agentgateway, through_agentgateway
from tests.llm_gateway.fakes import SPEC, Provider, no_wait, route

HEADER = {"openai": "authorization", "anthropic": "x-api-key", "google": "x-goog-api-key"}


def through_the_gateway(provider: str, issued: list[str]) -> Any:
    async def issue(call: RouteCall, ticket: Ticket) -> str:
        issued.append(f"at-{ticket.attempt_id}")
        return issued[-1]

    public = replace(route(provider), base_url=None)
    guard = GatewayGuard.of(SPEC, public, NullLedger(), sleep=no_wait, issue_token=issue)
    return agentgateway.chat_model(guard, "http://anthropic.example.test").model


@pytest.mark.parametrize("provider", ["openai", "anthropic", "google"])
async def test_each_send_has_a_new_token(provider: str, monkeypatch: pytest.MonkeyPatch) -> None:
    wire, issued = Provider(503).install(monkeypatch), []

    with pytest.raises(Exception):  # noqa: B017, PT011 - each SDK raises its own
        await through_the_gateway(provider, issued).ainvoke("hi")

    carried = [headers[HEADER[provider]] for _, _, headers in wire.sent]
    assert len(carried) == len(set(issued)) == 3
    assert [value.removeprefix("Bearer ") for value in carried] == issued
    assert f"key-{provider}" not in str(wire.sent)


async def test_a_stream_carries_its_token(monkeypatch: pytest.MonkeyPatch) -> None:
    from tests.llm_gateway.fakes import frame

    wire, issued = Provider(503, [frame("안녕"), "[DONE]"]).install(monkeypatch), []

    pieces = [piece.text async for piece in through_the_gateway("openai", issued).astream("hi")]

    assert "".join(pieces) == "안녕"
    assert [headers["authorization"] for _, _, headers in wire.sent] == [
        f"Bearer {token}" for token in issued
    ]


def test_a_route_without_an_issuer_is_refused() -> None:
    with pytest.raises(agentgateway.MissingAttemptToken):
        agentgateway.chat_model(
            GatewayGuard.of(SPEC, route("openai"), NullLedger()), "http://gateway.example.test"
        )


@pytest.mark.parametrize(
    ("provider", "address", "goes"),
    [
        ("openai", None, True),
        ("openai", "https://api.openai.com/v1", True),
        ("anthropic", "https://api.anthropic.com", True),
        ("google", "https://generativelanguage.googleapis.com/", True),
        ("openai", "http://api.openai.com/v1", False),
        ("openai", "https://api.openai.com:8443/v1", False),
        ("openai", "https://api.openai.com.example.test/v1", False),
        ("openai", "https://someone@api.openai.com/v1", False),
        ("openai", "https://litellm.internal/v1", False),
        ("openai_compatible", "https://api.openai.com/v1", False),
        ("openrouter", None, False),
    ],
)
def test_only_a_providers_own_address_leaves_through_the_gateway(
    provider: str, address: str | None, goes: bool, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(settings, "llm_gateway_transport", "agentgateway")
    named = Route(provider, "m", "key", address)
    assert through_agentgateway(named) is goes
    monkeypatch.setattr(settings, "llm_gateway_transport", "direct")
    assert not through_agentgateway(named)
