from __future__ import annotations

from types import ModuleType
from typing import Any

import pytest

from app.agent_runtime import lease_owned_model_client as owned
from app.config import settings
from app.llm_authz.server import create_app
from app.llm_authz.tokens import TokenUnavailable
from app.llm_gateway.contracts import NullLedger
from app.llm_gateway.guard import GatewayGuard
from app.llm_gateway.transports import direct
from app.outbound.transport import GuardTransport
from tests.llm_gateway.fakes import SPEC, route


@pytest.mark.parametrize("field", ["llm_authz_gateway_secret", "llm_authz_token_secret"])
@pytest.mark.parametrize("size", [0, 31, 32])
def test_authz_requires_both_startup_settings(
    monkeypatch: pytest.MonkeyPatch, field: str, size: int
) -> None:
    monkeypatch.setattr(settings, "llm_authz_token_secret", "t" * 32)
    monkeypatch.setattr(settings, "llm_authz_gateway_secret", "g" * 32)
    monkeypatch.setattr(settings, field, "v" * size)
    if size < 32:
        with pytest.raises(TokenUnavailable, match=field.upper()):
            create_app()
    else:
        assert create_app().routes


@pytest.mark.parametrize("provider", ["openai", "anthropic", "google"])
async def test_direct_model_clients_apply_the_outbound_policy(
    provider: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    built: list[Any] = []
    original = owned._new_async_transport

    def capture(lib: ModuleType) -> Any:
        transport = original(lib)
        built.append(transport)
        return transport

    monkeypatch.setattr(owned, "_new_async_transport", capture)
    guard = GatewayGuard.of(SPEC, route(provider), NullLedger())
    client = direct.chat_model(guard)
    try:
        assert built and all(isinstance(item, GuardTransport) for item in built)
    finally:
        await client.aclose()
