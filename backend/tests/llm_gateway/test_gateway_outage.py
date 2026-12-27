"""A worker that cannot reach agentgateway must not try a different model."""

from __future__ import annotations

from contextlib import aclosing
from typing import Any

import httpx
import httpx2
import pytest
from langchain.agents import create_agent
from langchain_core.messages import HumanMessage
from langgraph.checkpoint.memory import InMemorySaver

from app.agent_runtime import lease_owned_model_client as clients
from app.agent_runtime.lease_bound_model import LeaseProviderTransportError
from app.agent_runtime.lease_model_factory import LeaseOwnedModel
from app.llm_gateway.contracts import Failure, LLMErrorKind, RouteCall, Ticket
from app.llm_gateway.errors import AgentGatewayUnavailable, classify
from app.llm_gateway.guard import GatewayGuard
from app.llm_gateway.middleware import RouteFallbackMiddleware
from app.llm_gateway.transports import agentgateway, direct
from tests.llm_gateway.fakes import SPEC, Notes, Provider, no_wait, route

PROVIDERS = ["openai", "anthropic", "google"]
HEADER = {"openai": "authorization", "anthropic": "x-api-key", "google": "x-goog-api-key"}
GATEWAY = "gateway.example.test"


def _primary(provider: str, notes: Notes, issued: list[str]) -> LeaseOwnedModel:
    async def issue(call: RouteCall, ticket: Ticket) -> str:
        issued.append(str(ticket.attempt_id))
        return issued[-1]

    guard = GatewayGuard.of(
        SPEC, route(provider, base_url=None), notes, sleep=no_wait, issue_token=issue
    )
    return agentgateway.chat_model(guard, f"http://{GATEWAY}")


@pytest.mark.parametrize("provider", PROVIDERS)
@pytest.mark.parametrize("stream", [False, True])
async def test_gateway_connection_failure_retries_only_the_gateway(
    provider: str, stream: bool, monkeypatch: pytest.MonkeyPatch
) -> None:
    lib = httpx2 if provider == "anthropic" else httpx
    wire = Provider(lib.ConnectError).install(monkeypatch)
    issued: list[str] = []
    notes = Notes()

    async def read(primary: LeaseOwnedModel) -> None:
        if stream:
            async for _ in primary.model.astream("재고"):
                pytest.fail("No model answer is possible without a gateway connection")
        else:
            await primary.model.ainvoke("재고")

    async with aclosing(_primary(provider, notes, issued)) as primary:
        with pytest.raises(AgentGatewayUnavailable) as caught:
            await read(primary)

    refused = Failure(LLMErrorKind.GATEWAY, "no")
    assert classify(caught.value) == refused
    assert [outcome.failure for outcome in notes.closed] == [refused] * 3
    assert all(outcome.usage is None and not outcome.estimated for outcome in notes.closed)
    assert wire.hosts == [GATEWAY] * 3
    carried = [headers[HEADER[provider]].removeprefix("Bearer ") for _, _, headers in wire.sent]
    assert carried == issued and len(set(issued)) == 3


@pytest.mark.parametrize("provider", PROVIDERS)
@pytest.mark.parametrize("through_gateway", [True, False])
async def test_only_a_direct_provider_connection_failure_allows_a_fallback(
    provider: str, through_gateway: bool, monkeypatch: pytest.MonkeyPatch
) -> None:
    lib = httpx2 if provider == "anthropic" else httpx
    wire = Provider(lib.ConnectError, lib.ConnectError, lib.ConnectError, "예비").install(
        monkeypatch
    )
    backup = "anthropic" if provider == "openai" else "openai"
    alternate = GatewayGuard.of(SPEC, route(backup), Notes(), sleep=no_wait)
    primary = (
        _primary(provider, Notes(), [])
        if through_gateway
        else direct.chat_model(GatewayGuard.of(SPEC, route(provider), Notes(), sleep=no_wait))
    )
    async with aclosing(primary), aclosing(direct.chat_model(alternate)) as fallback:
        middleware: list[Any] = [RouteFallbackMiddleware([fallback.model])]
        agent = create_agent(primary.model, checkpointer=InMemorySaver(), middleware=middleware)

        async def invoke() -> Any:
            return await agent.ainvoke(
                {"messages": [HumanMessage(content="재고")]},
                config={"configurable": {"thread_id": "gateway-outage"}},
                durability="sync",
            )

        if through_gateway:
            with pytest.raises(AgentGatewayUnavailable) as caught:
                await invoke()
            assert classify(caught.value).kind is LLMErrorKind.GATEWAY
            assert wire.hosts == [GATEWAY] * 3
        else:
            response = await invoke()
            assert response["messages"][-1].text == "예비"
            assert wire.hosts == [f"{provider}.example.test"] * 3 + [f"{backup}.example.test"]


@pytest.mark.parametrize("provider", PROVIDERS)
async def test_sync_model_paths_keep_the_dispatch_permit_boundary(
    provider: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    def unexpected(_: Any) -> Any:
        pytest.fail("Synchronous sends may not open a connection")

    monkeypatch.setattr(clients, "_new_sync_transport", lambda lib: lib.MockTransport(unexpected))
    wire = Provider(503).install(monkeypatch)
    issued: list[str] = []
    async with aclosing(_primary(provider, Notes(), issued)) as primary:
        with pytest.raises(LeaseProviderTransportError, match="synchronous"):
            primary.model.invoke("재고")
        with pytest.raises(LeaseProviderTransportError, match="synchronous"):
            next(primary.model.stream("재고"))
    assert not issued and not wire.sent


@pytest.mark.parametrize(
    ("error", "through_gateway", "expected"),
    [
        (httpx.ConnectTimeout, True, Failure(LLMErrorKind.GATEWAY)),
        (httpx.PoolTimeout, True, Failure(LLMErrorKind.GATEWAY)),
        (httpx.ReadError, True, Failure(LLMErrorKind.CONNECT, "maybe")),
        (httpx.ReadTimeout, True, Failure(LLMErrorKind.TIMEOUT, "maybe")),
        (httpx.ConnectError, False, Failure(LLMErrorKind.CONNECT)),
    ],
)
async def test_only_a_failure_before_the_gateway_can_receive_is_unsent(
    error: type[httpx.TransportError], through_gateway: bool, expected: Failure
) -> None:
    transport = "agentgateway" if through_gateway else "direct"
    guard = GatewayGuard.of(SPEC, route(transport=transport), Notes(), sleep=no_wait)

    async def attempt() -> Any:
        raise error("unavailable")

    with pytest.raises((AgentGatewayUnavailable, httpx.TransportError)) as caught:
        await guard.send(attempt)
    assert classify(caught.value) == expected


@pytest.mark.parametrize("authority_offline", [True, False])
@pytest.mark.parametrize("backup", [True, False])
async def test_gateway_or_authorizer_unavailable_renews_each_token_without_switching_models(
    monkeypatch: pytest.MonkeyPatch, authority_offline: bool, backup: bool
) -> None:
    import openai

    from app.llm_authz.contract import VERDICT
    from app.llm_gateway.middleware import invoke_with_fallback

    headers = {VERDICT: "unavailable"} if authority_offline else {}
    wire = Provider(503, 503, 503, "예비 모델", headers=headers).install(monkeypatch)
    issued: list[str] = []
    notes = Notes()
    alternate = GatewayGuard.of(SPEC, route("anthropic"), notes, sleep=no_wait)

    async def ask(candidate: Any) -> str:
        return (await candidate.ainvoke("재고")).text

    async with (
        aclosing(_primary("openai", notes, issued)) as primary,
        aclosing(direct.chat_model(alternate)) as fallback,
    ):
        with pytest.raises(openai.InternalServerError) as unavailable:
            await invoke_with_fallback(primary.model, [fallback.model] if backup else [], ask)
    assert classify(unavailable.value).kind is LLMErrorKind.GATEWAY
    assert wire.hosts == [GATEWAY] * 3
    carried = [entry["authorization"].removeprefix("Bearer ") for _, _, entry in wire.sent]
    assert carried == issued and len(set(issued)) == 3
    for outcome in notes.closed:
        assert outcome.failure == Failure(LLMErrorKind.GATEWAY, "no", 503)
        assert outcome.usage is None and not outcome.estimated
