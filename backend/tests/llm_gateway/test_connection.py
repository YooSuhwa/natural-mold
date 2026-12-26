"""Probes use the requested address exactly once and do not book model spend."""

from __future__ import annotations

import httpx
import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import settings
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
