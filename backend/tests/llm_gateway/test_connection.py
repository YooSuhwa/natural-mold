"""Probes use the requested address exactly once and do not book model spend."""

from __future__ import annotations

import httpx
import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import settings
from app.llm_gateway.adapters import ProbePurpose, probe
from app.llm_gateway.contracts import NullLedger, RouteCall, Ticket
from app.models.execution_contract import Attempt
from app.services.model_test import run_embedding_test


async def test_embedding_probe_is_direct_unmetered_and_does_not_retry(
    db: AsyncSession,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    sent: list[httpx.Request] = []
    probes: list[RouteCall] = []
    opened = NullLedger.open

    async def record(self: NullLedger, call: RouteCall) -> Ticket:
        probes.append(call)
        return await opened(self, call)

    def answer(request: httpx.Request) -> httpx.Response:
        sent.append(request)
        return httpx.Response(503, json={"error": "unavailable"})

    monkeypatch.setattr(settings, "llm_gateway_transport", "agentgateway")
    monkeypatch.setattr(NullLedger, "open", record)
    result = await run_embedding_test(
        provider="openai",
        model_name="fixture",
        base_url=None,
        credential_data={"api_key": "synthetic-probe-key"},
        dimensions=2,
        transport=httpx.MockTransport(answer),
    )
    assert not result.success
    [request] = sent
    assert str(request.url) == "https://api.openai.com/v1/embeddings"
    assert request.headers["authorization"] == "Bearer synthetic-probe-key"
    assert "synthetic-probe-key" not in str(result.to_dict())
    assert [(call.spec.purpose, call.route.transport) for call in probes] == [
        ("model_test", "direct")
    ]
    assert await db.scalar(select(Attempt)) is None


async def test_moderation_is_recorded_and_keeps_the_required_direct_route(
    db: AsyncSession,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from langchain_core.messages import HumanMessage

    from app import database
    from app.agent_runtime.middleware_registry import build_middleware_instances
    from app.agent_runtime.model_client_cache import clear_model_cache
    from app.agent_runtime.runtime.models import _with_moderation_clients
    from app.models.spend_event import SpendEvent
    from tests.conftest import TEST_USER_ID, TestSession, seed_agent
    from tests.test_middleware_catalog_fixes import MODERATION, _cfg, _moderation_wire

    await seed_agent(db)
    await db.commit()
    monkeypatch.setattr(database, "async_session", TestSession)
    monkeypatch.setattr(settings, "llm_gateway_transport", "agentgateway")
    sent = _moderation_wire(monkeypatch)
    clear_model_cache()
    try:
        [middleware] = build_middleware_instances(_with_moderation_clients(MODERATION, _cfg()))
        await middleware.abefore_model({"messages": [HumanMessage("내용 확인")]}, None)
    finally:
        clear_model_cache()
    [request] = sent
    assert str(request.url) == "https://api.openai.com/v1/moderations"
    [attempt] = (await db.scalars(select(Attempt))).all()
    assert (attempt.purpose, attempt.transport) == ("moderation", "direct")
    [entry] = (await db.scalars(select(SpendEvent))).all()
    assert (entry.purpose, entry.user_id) == ("moderation", TEST_USER_ID)


async def test_list_credential_and_health_use_nonbilling_probes_on_the_requested_provider(
    db: AsyncSession,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from app.credentials.definitions.openai import definition
    from app.credentials.tester import CredentialTester
    from app.models.credential import Credential
    from app.services import health_check, model_discovery
    from tests.authz.unit_scope_fixture import TEST_TENANT_ID
    from tests.test_health_check import _seed_user_and_model
    from tests.test_model_discovery import _patch_async_client
    from tests.test_model_test import _stub_ainvoke

    model = await _seed_user_and_model()
    credential = await db.get_one(Credential, model.default_credential_id)
    probes: list[RouteCall] = []
    opened = NullLedger.open

    async def record(self: NullLedger, call: RouteCall) -> Ticket:
        probes.append(call)
        return await opened(self, call)

    def answer(request: httpx.Request) -> httpx.Response:
        assert str(request.url) == "https://api.openai.com/v1/models"
        return httpx.Response(200, json={"data": [{"id": "gpt-4o-mini"}]})

    monkeypatch.setattr(settings, "llm_gateway_transport", "agentgateway")
    monkeypatch.setattr(NullLedger, "open", record)
    with _patch_async_client(answer):
        result = await CredentialTester(tenant_id=TEST_TENANT_ID).run(
            definition, {"api_key": "fixture"}
        )
        assert result.success
        found = await model_discovery.discover_from_credential(db, credential)
        assert any(item.model_name == "gpt-4o-mini" for item in found)
    with _stub_ainvoke("ok"):
        history = await health_check.check_model(db, model=model, credential=credential)
    assert history.status == "healthy"
    assert [(p.spec.purpose, p.route.transport) for p in probes] == [
        ("credential_test", "direct"),
        ("list_models", "direct"),
        ("health_check", "direct"),
    ]
    assert await db.scalar(select(Attempt)) is None


@pytest.mark.parametrize(
    "purpose", ["model_test", "credential_test", "health_check", "list_models"]
)
async def test_failed_probe_can_be_repeated_without_spending_or_falling_back(
    db: AsyncSession, purpose: ProbePurpose, monkeypatch: pytest.MonkeyPatch
) -> None:
    from app.models.execution_contract import Reservation
    from app.models.spend_event import SpendEvent

    monkeypatch.setattr(settings, "llm_gateway_transport", "agentgateway")
    monkeypatch.setattr(settings, "llm_agentgateway_url", "http://gateway.test")
    opened = NullLedger.open
    admitted: list[RouteCall] = []

    async def record(self: NullLedger, call: RouteCall) -> Ticket:
        admitted.append(call)
        return await opened(self, call)

    monkeypatch.setattr(NullLedger, "open", record)
    replies = iter([503, 200, 200])

    async def check() -> str:
        response = httpx.Response(
            next(replies), request=httpx.Request("GET", "https://example.test/v1/models")
        )
        response.raise_for_status()
        return "연결됨"

    with pytest.raises(httpx.HTTPStatusError) as failed:
        await probe(purpose, "openai", check)
    assert failed.value.response.status_code == 503
    assert await probe(purpose, "openai", check) == "연결됨"
    first, recovered = admitted
    for call in (first, recovered):
        assert (call.spec.purpose, call.route.transport) == (purpose, "direct")
    assert first.logical.call_id != recovered.logical.call_id

    monkeypatch.setenv("LLM_GATEWAY_CALLERS", "memory_index")
    assert await probe(purpose, "openai", check) == "연결됨"
    final = admitted[-1]
    assert final.logical.call_id not in {first.logical.call_id, recovered.logical.call_id}
    assert (final.spec.purpose, final.route.transport) == (purpose, "direct")
    assert await db.scalar(select(Attempt)) is None
    assert await db.scalar(select(Reservation)) is None
    assert await db.scalar(select(SpendEvent)) is None


@pytest.mark.parametrize("restore", [False, True])
async def test_failed_moderation_releases_its_reservation_and_only_the_next_request_recovers(
    db: AsyncSession, monkeypatch: pytest.MonkeyPatch, restore: bool
) -> None:
    import openai
    from langchain_core.messages import HumanMessage

    from app import database
    from app.agent_runtime.middleware_registry import build_middleware_instances
    from app.agent_runtime.model_client_cache import clear_model_cache
    from app.agent_runtime.runtime.models import _with_moderation_clients
    from app.models.execution_contract import Reservation
    from app.models.spend_event import SpendEvent
    from app.outbound import client as outbound
    from tests.conftest import TestSession, seed_agent
    from tests.test_middleware_catalog_fixes import MODERATION, _cfg

    await seed_agent(db)
    await db.commit()
    monkeypatch.setattr(database, "async_session", TestSession)
    monkeypatch.setattr(settings, "llm_gateway_transport", "agentgateway")
    replies = iter((200, 503, 200) if restore else (503, 200))

    def reply(request: httpx.Request) -> httpx.Response:
        assert str(request.url) == "https://api.openai.com/v1/moderations"
        return httpx.Response(
            next(replies),
            json={
                "id": "checked",
                "model": "omni-moderation-latest",
                "results": [{"flagged": False}],
                "usage": {"prompt_tokens": 17, "completion_tokens": 0},
            },
        )

    wire = httpx.MockTransport(reply)
    monkeypatch.setattr(
        outbound, "outbound_http_client", lambda **_kw: httpx.AsyncClient(transport=wire)
    )
    monkeypatch.setattr(
        outbound, "outbound_sync_http_client", lambda **_kw: httpx.Client(transport=wire)
    )
    clear_model_cache()
    try:
        if restore:
            with monkeypatch.context() as legacy:
                legacy.setenv("LLM_GATEWAY_CALLERS", "image_description")
                [before] = build_middleware_instances(_with_moderation_clients(MODERATION, _cfg()))
                await before.abefore_model({"messages": [HumanMessage("전환 전")]}, None)
                assert await db.scalar(select(Attempt.outcome)) == "success"
                assert await db.scalar(select(SpendEvent.tokens_in)) == 17
        [middleware] = build_middleware_instances(_with_moderation_clients(MODERATION, _cfg()))
        with pytest.raises(openai.InternalServerError):
            await middleware.abefore_model({"messages": [HumanMessage("첫 질문")]}, None)
        [failed] = (await db.scalars(select(Attempt).where(Attempt.error_kind.is_not(None)))).all()
        assert (failed.transport, failed.error_kind) == ("direct", "server")
        released = (
            await db.scalars(select(Reservation).filter_by(effect_id=failed.effect_id))
        ).one()
        assert released.state == "released"
        assert list(await db.scalars(select(SpendEvent.tokens_in))) == ([17] if restore else [])
        await middleware.abefore_model({"messages": [HumanMessage("다음 질문")]}, None)
    finally:
        clear_model_cache()
    entries = (await db.scalars(select(SpendEvent))).all()
    assert [(entry.purpose, entry.tokens_in, entry.tokens_out) for entry in entries] == [
        ("moderation", 17, 0)
    ] * (2 if restore else 1)
    assert await db.scalar(select(Reservation).where(Reservation.state == "dispatching")) is None
