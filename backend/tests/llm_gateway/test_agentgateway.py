"""Every send through agentgateway carries a token of its own and never the provider's key."""

from __future__ import annotations

from typing import Any

import pytest

from app.llm_gateway.contracts import NullLedger, RouteCall, Ticket
from app.llm_gateway.guard import GatewayGuard
from app.llm_gateway.transports import agentgateway
from tests.llm_gateway.fakes import SPEC, Provider, no_wait, route

HEADER = {"openai": "authorization", "anthropic": "x-api-key", "google": "x-goog-api-key"}


def through_the_gateway(provider: str, issued: list[str]) -> Any:
    async def issue(call: RouteCall, ticket: Ticket) -> str:
        issued.append(f"at-{ticket.attempt_id}")
        return issued[-1]

    guard = GatewayGuard.of(SPEC, route(provider), NullLedger(), sleep=no_wait, issue_token=issue)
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
