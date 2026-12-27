"""Auxiliary sends carry their own purpose, price and connection."""

from __future__ import annotations

from dataclasses import replace
from decimal import Decimal
from uuid import uuid4

import pytest
from pydantic import ValidationError

from app.config import Settings, settings
from app.models.model import Model
from tests.llm_gateway.fakes import SPEC, Provider, route


@pytest.mark.parametrize(
    ("endpoint", "secret", "missing"),
    [
        ("", "t" * 32, "LLM_AGENTGATEWAY_URL"),
        (" ", "t" * 32, "LLM_AGENTGATEWAY_URL"),
        ("http://gateway/path", "t" * 32, "LLM_AGENTGATEWAY_URL"),
        ("http://gateway:4000", "", "LLM_AUTHZ_TOKEN_SECRET"),
        ("http://gateway:4000", "t" * 31, "LLM_AUTHZ_TOKEN_SECRET"),
        ("http://gateway:4000", " " * 32, "LLM_AUTHZ_TOKEN_SECRET"),
    ],
)
def test_missing_transport_config_stops_startup(endpoint: str, secret: str, missing: str):
    with pytest.raises(ValidationError, match=missing):
        Settings(
            llm_gateway_transport="agentgateway",
            llm_agentgateway_url=endpoint,
            llm_authz_token_secret=secret,
        )


def test_worker_can_use_agentgateway_without_the_authorizers_private_secret():
    Settings(
        llm_gateway_transport="agentgateway",
        llm_agentgateway_url="http://llm-gateway:4000",
        llm_authz_token_secret="t" * 32,
        llm_authz_gateway_secret="",
    )


def test_default_selection_and_explicit_rollback(monkeypatch: pytest.MonkeyPatch):
    from app.llm_gateway.credentials import gateway_enabled

    for purpose in (
        "followup",
        "room_router",
        "private_chat",
        "memory",
        "workflow_edit",
        "workflow_node",
        "model_routing",
    ):
        assert gateway_enabled(purpose)
    assert settings.llm_gateway_reserve == "observe"
    monkeypatch.setattr(settings, "llm_gateway_callers", "room_router, memory  ")
    assert gateway_enabled("memory")
    assert not gateway_enabled("room")
    assert not gateway_enabled("followup")
    monkeypatch.setattr(settings, "llm_gateway_callers", "")
    assert not gateway_enabled("memory")


def test_model_route_uses_selected_credential_and_rates():
    from app.llm_gateway.credentials import model_route

    selected = uuid4()
    catalog = Model(
        id=uuid4(),
        provider="openai",
        model_name="test",
        default_credential_id=uuid4(),
        cost_per_input_token=Decimal("0.00001"),
        cost_per_output_token=Decimal("0.00002"),
        cost_per_cache_read_token=Decimal("0.000003"),
        cost_per_cache_write_token=Decimal("0.000014"),
        max_output_tokens=1200,
    )
    target = model_route(catalog, "test", credential_id=selected)
    assert target.credential_id == selected
    assert target.model_id == catalog.id
    assert target.max_output_tokens == 1200
    assert target.input_price == catalog.cost_per_input_token
    assert target.output_price == catalog.cost_per_output_token
    assert target.cache_read_price == catalog.cost_per_cache_read_token
    assert target.cache_write_price == catalog.cost_per_cache_write_token


@pytest.mark.parametrize(
    ("purpose", "limit"),
    [
        ("followup", 1),
        ("private_chat", 1),
        ("room_router", 1),
        ("model_routing", 1),
        ("memory", 3),
        ("workflow_node", 3),
        ("workflow_edit", 3),
    ],
)
async def test_each_auxiliary_purpose_applies_its_send_limit(monkeypatch, purpose, limit):
    from openai import InternalServerError

    from app.llm_gateway import credentials
    from tests.llm_gateway.fakes import Notes, no_wait

    wire = Provider(503).install(monkeypatch)
    notes = Notes()
    guard = credentials.guard_for_call
    monkeypatch.setattr(
        credentials,
        "guard_for_call",
        lambda *args, **kwargs: guard(*args, **kwargs, sleep=no_wait),
    )
    spec = replace(SPEC, purpose=purpose)
    async with credentials.auxiliary_chat(spec, route(), enabled=True, ledger=notes) as chat:
        with pytest.raises(InternalServerError):
            await chat.ainvoke("공급자 점검 중")
    assert len(wire.sent) == limit
    assert [outcome.final for outcome in notes.closed] == [False] * (limit - 1) + [True]
