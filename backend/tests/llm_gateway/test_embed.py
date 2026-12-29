"""Memory embeddings reserve before sending, then settle only the provider's charge."""

from __future__ import annotations

import asyncio
import json
from decimal import Decimal
from typing import Any

import httpx
import numpy as np
import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app import database
from app.config import settings
from app.llm_gateway.contracts import Outcome, RouteCall, Ticket
from app.llm_gateway.ledger import PostgresLedger
from app.models.execution_contract import Attempt, CompanyCharge, Reservation
from app.models.organization import Tenant
from app.models.spend_event import SpendEvent
from app.outbound.client import outbound_http_client
from app.services import memory_embedder, memory_vectors
from tests.authz.unit_scope_fixture import TEST_ORG_ID, TEST_TENANT_ID, unit_context
from tests.conftest import TEST_USER_ID, TestSession, make_model, seed_agent


@pytest.fixture
async def embedder(
    db: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> memory_embedder.OpenAIShapedEmbedder:
    monkeypatch.setattr(database, "async_session", TestSession)
    await seed_agent(db)
    model = await make_model(
        db,
        model_name="synthetic-vector",
        kind="embedding",
        embedding_dimensions=2,
        cost_per_input_token=Decimal("0.00002"),
    )
    tenant = await db.get_one(Tenant, TEST_TENANT_ID)
    result = memory_vectors.bind_embedder(
        tenant,
        model,
        api_key="example-model-key",
        key_base_url=None,
        org_id=TEST_ORG_ID,
    )
    assert result is not None
    await db.commit()
    return result


@pytest.fixture
def wire(monkeypatch: pytest.MonkeyPatch) -> list[httpx.Request]:
    sent: list[httpx.Request] = []

    def answer(request: httpx.Request) -> httpx.Response:
        sent.append(request)
        return httpx.Response(
            200,
            json={
                "data": [{"index": 0, "embedding": [3, 4]}],
                "usage": {"prompt_tokens": 11, "total_tokens": 11},
            },
        )

    def client(**kwargs: Any) -> httpx.AsyncClient:
        return outbound_http_client(**kwargs, transport=httpx.MockTransport(answer))

    monkeypatch.setattr("app.llm_gateway.adapters.outbound_http_client", client)
    return sent


async def test_index_records_the_input_only_price_once(
    db: AsyncSession,
    embedder: memory_embedder.OpenAIShapedEmbedder,
    wire: list[httpx.Request],
) -> None:
    [vector] = await embedder.embed(["기억 색인"], seconds=30.0)
    assert np.allclose(vector, [0.6, 0.8])
    [request] = wire
    assert str(request.url) == "https://api.openai.com/v1/embeddings"
    assert json.loads(request.content) == {
        "model": "synthetic-vector",
        "input": ["기억 색인"],
        "dimensions": 2,
    }
    [attempt] = (await db.scalars(select(Attempt))).all()
    assert (attempt.purpose, attempt.tokens_in, attempt.tokens_out) == ("memory_index", 11, 0)
    assert attempt.cost_source == "catalog"
    [charge] = (await db.scalars(select(CompanyCharge))).all()
    assert charge.amount_usd == Decimal("0.00022")
    assert await db.scalar(select(Reservation).where(Reservation.state == "dispatching")) is None


async def test_search_returns_before_reconciliation_even_in_enforce_mode(
    db: AsyncSession,
    embedder: memory_embedder.OpenAIShapedEmbedder,
    wire: list[httpx.Request],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    entered, release, done = asyncio.Event(), asyncio.Event(), asyncio.Event()
    close = PostgresLedger.close
    modes: list[str] = []

    async def held(
        self: PostgresLedger, call: RouteCall, ticket: Ticket, outcome: Outcome
    ) -> Decimal | None:
        modes.append(self.limits)
        entered.set()
        await release.wait()
        try:
            return await close(self, call, ticket, outcome)
        finally:
            done.set()

    monkeypatch.setattr(settings, "llm_gateway_reserve", "enforce")
    monkeypatch.setattr(PostgresLedger, "close", held)
    try:
        async with asyncio.timeout(30):
            [result] = await memory_embedder.search_embeddings(
                embedder,
                unit_context(TEST_USER_ID),
                ["기억 검색"],
                seconds=settings.memory_embedding_timeout_seconds,
            )
            await entered.wait()
            assert np.allclose(result, [0.6, 0.8])
            assert modes == ["observe"]
    finally:
        release.set()
    async with asyncio.timeout(30):
        await done.wait()
    [entry] = (await db.scalars(select(SpendEvent))).all()
    assert (entry.purpose, entry.user_id, entry.tokens_in, entry.cost_usd) == (
        "memory_search",
        TEST_USER_ID,
        11,
        Decimal("0.00022"),
    )


async def test_index_does_not_send_without_reservation(
    embedder: memory_embedder.OpenAIShapedEmbedder,
    wire: list[httpx.Request],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def offline(self: PostgresLedger, call: RouteCall) -> Ticket:
        raise ConnectionError("isolated ledger unavailable")

    monkeypatch.setattr(PostgresLedger, "open", offline)
    with pytest.raises(ConnectionError, match="isolated ledger unavailable"):
        await embedder.embed(["예약 전"], seconds=30.0)
    assert wire == []


async def test_official_embeddings_exchange_the_attempt_token_for_a_single_send(
    db: AsyncSession,
    embedder: memory_embedder.OpenAIShapedEmbedder,
    wire: list[httpx.Request],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from dataclasses import replace
    from uuid import uuid4

    from app.llm_authz.tokens import verify

    monkeypatch.setattr(settings, "llm_gateway_transport", "agentgateway")
    monkeypatch.setattr(settings, "llm_agentgateway_url", "http://gateway.test")
    monkeypatch.setattr(settings, "llm_authz_token_secret", "fixture" * 8)
    credential = uuid4()
    official = replace(embedder, credential_id=credential)
    [vector] = await official.embed(["문서"], seconds=30.0)
    assert np.allclose(vector, [0.6, 0.8])
    [request] = wire
    assert str(request.url) == "http://gateway.test/openai/v1/embeddings"
    grant = verify(request.headers["authorization"].removeprefix("Bearer "))
    [attempt] = (await db.scalars(select(Attempt))).all()
    assert (attempt.attempt_id, attempt.transport) == (grant.attempt_id, "agentgateway")
    assert (grant.credential_id, grant.tenant_id, grant.model_name) == (
        credential,
        TEST_TENANT_ID,
        embedder.model,
    )
    assert attempt.ended_at is not None
    assert await db.scalar(select(Reservation).where(Reservation.state == "dispatching")) is None


async def test_gateway_unavailable_never_replays_an_embedding_directly(
    db: AsyncSession,
    embedder: memory_embedder.OpenAIShapedEmbedder,
    wire: list[httpx.Request],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from app.llm_gateway import adapters

    def unavailable(request: httpx.Request) -> httpx.Response:
        wire.append(request)
        return httpx.Response(503)

    monkeypatch.setattr(settings, "llm_gateway_transport", "agentgateway")
    monkeypatch.setattr(settings, "llm_agentgateway_url", "http://gateway.test")
    monkeypatch.setattr(settings, "llm_authz_token_secret", "fixture" * 8)
    monkeypatch.setattr(
        adapters,
        "outbound_http_client",
        lambda **_kw: httpx.AsyncClient(transport=httpx.MockTransport(unavailable)),
    )
    with pytest.raises(httpx.HTTPStatusError):
        await embedder.embed(["문서"], seconds=30.0)
    [request] = wire
    assert request.url.host == "gateway.test"
    [attempt] = (await db.scalars(select(Attempt))).all()
    assert (attempt.http_status, attempt.error_kind) == (503, "gateway")
    assert await db.scalar(select(Reservation).where(Reservation.state == "dispatching")) is None


async def test_registered_address_stays_direct_with_either_transport(
    db: AsyncSession,
    embedder: memory_embedder.OpenAIShapedEmbedder,
    wire: list[httpx.Request],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from dataclasses import replace

    monkeypatch.setattr(settings, "llm_gateway_transport", "agentgateway")
    custom = replace(embedder, base_url="https://catalog.test/v1")
    [before] = await custom.embed(["문서"], seconds=30.0)
    monkeypatch.setattr(settings, "llm_gateway_transport", "direct")
    [after] = await custom.embed(["문서"], seconds=30.0)
    metered, original = wire
    assert metered.url == original.url == httpx.URL("https://catalog.test/v1/embeddings")
    assert metered.content == original.content
    assert np.allclose(before, after)
    attempts = (await db.scalars(select(Attempt))).all()
    assert [(item.transport, item.tokens_in) for item in attempts] == [("direct", 11)] * 2


@pytest.mark.parametrize(("requested", "budget"), [(30.0, 1.0), (0.5, 0.5)])
async def test_search_caps_the_provider_deadline_without_widening_a_shorter_budget(
    db: AsyncSession,
    embedder: memory_embedder.OpenAIShapedEmbedder,
    wire: list[httpx.Request],
    monkeypatch: pytest.MonkeyPatch,
    requested: float,
    budget: float,
) -> None:
    from dataclasses import replace
    from uuid import uuid4

    context = unit_context(TEST_USER_ID)
    with pytest.raises(PermissionError, match="embedding_scope_changed"):
        await memory_embedder.search_embeddings(
            replace(embedder, org_id=uuid4()), context, ["다른 조직"], seconds=requested
        )
    assert not wire
    from app.llm_gateway.guard import drain_search_settlements

    monkeypatch.setenv("LLM_GATEWAY_CALLERS", "memory_index")
    assert await db.scalar(select(Attempt)) is None
    assert await db.scalar(select(SpendEvent)) is None
    [vector] = await memory_embedder.search_embeddings(
        embedder, context, ["기억 검색"], seconds=requested
    )
    assert np.allclose(vector, [0.6, 0.8])
    [request] = wire
    assert request.extensions["timeout"]["read"] == budget
    await drain_search_settlements()
    [attempt] = (await db.scalars(select(Attempt))).all()
    assert (attempt.transport, attempt.tokens_in) == ("direct", 11)
    [charge] = (await db.scalars(select(SpendEvent))).all()
    assert (charge.purpose, charge.user_id, charge.cost_usd) == (
        "memory_search",
        TEST_USER_ID,
        Decimal("0.00022"),
    )


async def test_search_releases_a_failed_request_and_charges_only_the_next_query(
    db: AsyncSession,
    embedder: memory_embedder.OpenAIShapedEmbedder,
    wire: list[httpx.Request],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from app.llm_gateway.guard import drain_search_settlements

    def unavailable(request: httpx.Request) -> httpx.Response:
        wire.append(request)
        return httpx.Response(503)

    def offline(**kwargs: Any) -> httpx.AsyncClient:
        return outbound_http_client(**kwargs, transport=httpx.MockTransport(unavailable))

    context = unit_context(TEST_USER_ID)
    with monkeypatch.context() as outage:
        outage.setattr("app.llm_gateway.adapters.outbound_http_client", offline)
        with pytest.raises(httpx.HTTPStatusError) as error:
            await memory_embedder.search_embeddings(embedder, context, ["첫 질문"], seconds=30.0)
    assert error.value.response.status_code == 503
    await drain_search_settlements()
    [failed] = wire
    assert failed.extensions["timeout"]["read"] == 1.0
    assert await db.scalar(select(Reservation.state)) == "released"
    assert await db.scalar(select(SpendEvent)) is None

    [vector] = await memory_embedder.search_embeddings(
        embedder, context, ["다음 질문"], seconds=0.5
    )
    await drain_search_settlements()
    assert np.allclose(vector, [0.6, 0.8])
    [_, recovered] = wire
    assert recovered.extensions["timeout"]["read"] == 0.5
    assert json.loads(recovered.content)["input"] == ["다음 질문"]
    [charge] = (await db.scalars(select(SpendEvent))).all()
    assert (charge.purpose, charge.user_id, charge.cost_usd) == (
        "memory_search",
        TEST_USER_ID,
        Decimal("0.00022"),
    )
    assert await db.scalar(select(Reservation).where(Reservation.state == "dispatching")) is None
