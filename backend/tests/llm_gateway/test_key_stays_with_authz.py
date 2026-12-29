"""A worker sends authorized credential IDs, keeping direct and probe credentials local."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from app.agent_runtime import credential_resolution
from app.config import settings
from app.credentials import boundary
from app.exceptions import AppError
from app.models.credential import Credential
from app.services import system_credential_resolver


@pytest.mark.parametrize(
    ("provider", "definition"),
    [("openai", "openai"), ("anthropic", "anthropic"), ("google", "google_genai")],
)
async def test_authorized_official_chat_never_opens_the_provider_key_in_the_worker(
    monkeypatch: pytest.MonkeyPatch, provider: str, definition: str
) -> None:
    credential = Credential(id=uuid4(), definition_key=definition, status="active")
    model = SimpleNamespace(provider=provider, base_url=None)
    opened = AsyncMock(return_value={"api_key": "fixture-direct-key"})
    monkeypatch.setattr(credential_resolution, "open_values", opened)
    monkeypatch.setattr(settings, "llm_gateway_transport", "agentgateway")
    assert await credential_resolution.usable_chat_key(credential, model) == ""
    opened.assert_not_awaited()
    model.base_url = "https://registered.example.test/v1"
    assert await credential_resolution.usable_chat_key(credential, model) == "fixture-direct-key"
    monkeypatch.setattr(settings, "llm_gateway_transport", "direct")
    model.base_url = None
    assert await credential_resolution.usable_chat_key(credential, model) == "fixture-direct-key"


@pytest.mark.parametrize("expired", [False, True])
@pytest.mark.parametrize(
    ("provider", "definition"),
    [("openai", "openai"), ("anthropic", "anthropic"), ("google", "google_genai")],
)
async def test_masking_opens_only_the_keys_this_process_sends(
    monkeypatch: pytest.MonkeyPatch, provider: str, definition: str, expired: bool
) -> None:
    credential = Credential(id=uuid4(), definition_key=definition, status="active")
    if expired:
        credential.expires_on = datetime.now(UTC).date() - timedelta(days=1)
    model = SimpleNamespace(provider=provider, base_url=None)
    opened = AsyncMock(return_value={"api_key": "fixture-direct-key"})
    monkeypatch.setattr(credential_resolution, "open_values", opened)
    monkeypatch.setattr(settings, "llm_gateway_transport", "agentgateway")
    usable = credential_resolution.usable_chat_key
    assert await usable(credential, model, redaction=True) == ""
    opened.assert_not_awaited()
    model.base_url = "https://registered.example.test/v1"
    assert await usable(credential, model, redaction=True) == "fixture-direct-key"
    monkeypatch.setattr(settings, "llm_gateway_transport", "direct")
    model.base_url = None
    assert await usable(credential, model, redaction=True) == "fixture-direct-key"


@pytest.mark.parametrize("definition", ["openai", "http_bearer"])
async def test_calendar_day_expiry_blocks_model_and_tool_operations_without_losing_masking(
    monkeypatch: pytest.MonkeyPatch,
    definition: str,
) -> None:
    credential = Credential(id=uuid4(), definition_key=definition, status="active")
    today = datetime.now(UTC).date()
    decrypt = AsyncMock(return_value={"api_key": "fixture-value"})
    monkeypatch.setattr(boundary.credential_service, "decrypt_with_external", decrypt)
    assert (await boundary.open_values(credential, "run"))["api_key"] == "fixture-value"
    credential.expires_on = today
    assert (await boundary.open_values(credential, "run"))["api_key"] == "fixture-value"
    credential.expires_on = today - timedelta(days=1)
    decrypt.reset_mock()
    for purpose in ("run", "probe", "system", "install"):
        with pytest.raises(AppError) as refused:
            await boundary.open_values(credential, purpose)
        assert refused.value.code == "credential_expired"
    decrypt.assert_not_awaited()
    assert (await boundary.open_values(credential, "redaction"))["api_key"] == "fixture-value"
    assert (await boundary.open_values(credential, "refresh"))["api_key"] == "fixture-value"


async def test_direct_worker_env_is_limited_to_openrouter_in_gateway_mode(
    db: AsyncSession,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(settings, "llm_gateway_transport", "agentgateway")
    for provider in ("openai", "google", "anthropic", "openrouter"):
        monkeypatch.setitem(
            system_credential_resolver.PROVIDER_API_KEY_MAP, provider, "fixture-env"
        )
    assert (
        await system_credential_resolver.resolve_system_api_key(db, "openrouter") == "fixture-env"
    )
    for provider in ("openai", "google", "anthropic"):
        assert await system_credential_resolver.resolve_system_api_key(db, provider) is None
    monkeypatch.setattr(settings, "llm_gateway_transport", "direct")
    assert await system_credential_resolver.resolve_system_api_key(db, "openai") == "fixture-env"


@pytest.mark.parametrize(
    ("provider", "mode", "host"),
    [
        ("openai", "direct", "api.openai.com"),
        ("openrouter", "agentgateway", "openrouter.ai"),
    ],
)
async def test_direct_and_openrouter_chat_still_reach_their_own_provider(
    monkeypatch: pytest.MonkeyPatch, provider: str, mode: str, host: str
) -> None:
    from app.llm_gateway import transports
    from app.llm_gateway.contracts import NullLedger, Route
    from app.llm_gateway.guard import GatewayGuard
    from tests.llm_gateway.fakes import ANSWERS, SPEC, Provider

    monkeypatch.setattr(settings, "llm_gateway_transport", mode)
    monkeypatch.setitem(ANSWERS, host.split(".")[0], ANSWERS["openai"])
    endpoint = "https://openrouter.ai/api/v1" if provider == "openrouter" else None
    credential = Credential(id=uuid4(), definition_key=provider, status="active")
    model = SimpleNamespace(provider=provider, base_url=endpoint)
    opened = AsyncMock(return_value={"api_key": "direct-fixture"})
    monkeypatch.setattr(credential_resolution, "open_values", opened)
    key = await credential_resolution.usable_chat_key(credential, model)
    assert key == "direct-fixture"
    wire = Provider("직접 응답").install(monkeypatch)
    route = Route(provider, "gpt-4o-mini", key, base_url=endpoint, credential_id=credential.id)
    client = transports.chat_model(GatewayGuard.of(SPEC, route, NullLedger()))
    try:
        answer = await client.model.ainvoke("안녕하세요")
    finally:
        await client.aclose()
    assert answer.text == "직접 응답"
    assert wire.sent[0][0] == host
    assert wire.sent[0][2]["authorization"] == "Bearer direct-fixture"


def test_prepared_primary_and_fallback_bind_only_their_own_credential_ids(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from dataclasses import replace

    from app.agent_runtime.prepared_run_input_policy import lease_model_spec_for
    from app.agent_runtime.runtime.gateway_chat import MiddlewareModelCredentialRequiredError
    from app.agent_runtime.runtime.models import validate_middleware_model_routes
    from tests.agent_runtime.test_direct_stream_retry import _config

    monkeypatch.setattr(settings, "llm_gateway_transport", "agentgateway")
    primary, backup = uuid4(), uuid4()
    entry = {
        "provider": "anthropic",
        "model_name": "claude-sonnet-4-6",
        "base_url": None,
        "api_key": "",
        "model_id": str(uuid4()),
        "resolved_credential_id": str(backup),
    }
    config = replace(
        _config(),
        provider="openai",
        base_url=None,
        api_key="",
        model_id=str(uuid4()),
        resolved_model_credential_id=str(primary),
        model_fallback_chain=[entry],
        provider_api_keys={"openai": ""},
    )
    spec = lease_model_spec_for(config)
    assert spec.gateway and spec.gateway.route.credential_id == primary
    fallback = spec.gateway.fallbacks[0]
    assert fallback.gateway and fallback.gateway.route.credential_id == backup
    assert not spec.api_key and not fallback.api_key
    with pytest.raises(MiddlewareModelCredentialRequiredError):
        lease_model_spec_for(replace(config, resolved_model_credential_id=None))
    with pytest.raises(MiddlewareModelCredentialRequiredError):
        lease_model_spec_for(
            replace(config, model_fallback_chain=[{**entry, "resolved_credential_id": None}])
        )
    with pytest.raises(MiddlewareModelCredentialRequiredError):
        validate_middleware_model_routes(
            replace(config, middleware_configs=[{"type": "openai_moderation"}])
        )
    with pytest.raises(MiddlewareModelCredentialRequiredError):
        lease_model_spec_for(replace(config, base_url="https://private.example/v1"))


def test_compose_passes_provider_key_file_only_to_llm_authz() -> None:
    from pathlib import Path

    import yaml

    root = Path(__file__).resolve().parents[3]
    services = yaml.safe_load((root / "docker-compose.yml").read_text())["services"]
    assert services["llm-authz"]["environment"]["MOLDY_LLM_AUTHZ_PROCESS"] == "1"
    for name, service in services.items():
        files = [item["path"] for item in service.get("env_file", ())]
        if name == "llm-authz":
            assert "./backend/.env.llm" in files
            continue
        assert "./backend/.env.llm" not in files
        if "./backend/.env" in files:
            env = service["environment"]
            assert env["MOLDY_LLM_AUTHZ_PROCESS"] == "0"
            for key in ("OPENAI_API_KEY", "ANTHROPIC_API_KEY", "GOOGLE_API_KEY"):
                assert env[key] == ""
            assert "OPENROUTER_API_KEY" not in env


async def test_embedding_and_image_authorization_keep_the_approved_id(
    db: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    from app.models.organization import Tenant
    from app.schemas.org_image_description import ImageDescriptionPolicy
    from app.services.chat import image_description_provider

    saved = Credential(
        id=uuid4(),
        status="active",
        definition_key="openai",
        allowed_hosts=["api.openai.com", "fixture.example"],
    )
    tenant = Tenant(id=uuid4(), name="Acme", slug="acme-keys", secrets_namespace="tenants/keys")
    db.add(tenant)
    await db.flush()
    policy = ImageDescriptionPolicy(
        model_id=uuid4(), provider="openai", base_url="https://api.openai.com/v1"
    )
    opened = AsyncMock(return_value={"api_key": "synthetic-direct"})
    monkeypatch.setattr(settings, "llm_gateway_transport", "agentgateway")
    monkeypatch.setattr(
        system_credential_resolver, "setting_credential", AsyncMock(return_value=saved)
    )
    monkeypatch.setattr(system_credential_resolver, "open_values", opened)
    monkeypatch.setattr(image_description_provider, "open_values", opened)
    official = await system_credential_resolver.open_model_credential(
        db,
        credential_id=saved.id,
        provider="openai",
        tenant=tenant,
        model_base_url=policy.base_url,
    )
    assert official == ("", None, saved.id)
    assert await image_description_provider._dispatch_key(saved, policy) == ""
    opened.assert_not_awaited()
    direct = await system_credential_resolver.open_model_credential(
        db,
        credential_id=saved.id,
        provider="openai",
        tenant=tenant,
        model_base_url="https://fixture.example/v1",
    )
    assert direct == ("synthetic-direct", None, saved.id)
    saved.allowed_hosts = ["fixture.example"]
    for address in (None, policy.base_url):
        assert await system_credential_resolver.open_model_credential(
            db, credential_id=saved.id, provider="openai", tenant=tenant, model_base_url=address
        ) == (None, None, None)
    monkeypatch.setattr(settings, "llm_gateway_transport", "direct")
    assert await image_description_provider._dispatch_key(saved, policy) == "synthetic-direct"


def test_probe_tells_the_operator_how_to_enable_a_direct_connection(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from app.agent_runtime.model_provider_builders import create_chat_model_for_test

    monkeypatch.setattr(settings, "llm_gateway_transport", "agentgateway")
    monkeypatch.setenv("OPENAI_API_KEY", "ignored-fixture")
    with pytest.raises(AppError, match="시스템 자격 증명") as denied:
        create_chat_model_for_test("openai", "fixture", api_key=None)
    assert denied.value.code == "system_credential_required"


async def test_middleware_costs_keep_the_authorized_reference_without_plaintext(
    db: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    from dataclasses import replace
    from decimal import Decimal

    from app.agent_runtime.runtime.middleware_catalog import middleware_catalog
    from app.agent_runtime.runtime.models import (
        MiddlewareModelCredentialRequiredError,
        validate_middleware_model_routes,
    )
    from app.models.model import Model
    from tests.agent_runtime.test_direct_stream_retry import _config
    from tests.authz.d04_support import seed_scope
    from tests.conftest import TestSession

    monkeypatch.setattr(settings, "llm_gateway_transport", "agentgateway")
    monkeypatch.setattr("app.database.async_session", TestSession)
    await seed_scope(db)
    selector = Model(
        id=uuid4(),
        provider="openai",
        model_name="select-tools",
        display_name="Selector",
        cost_per_input_token=Decimal("0.000001"),
        cost_per_output_token=Decimal("0.000004"),
    )
    db.add(selector)
    await db.commit()
    name = f"openai:{selector.model_name}"
    middleware = [{"type": "llm_tool_selector", "params": {"model": name}}]
    cfg = replace(
        _config(),
        provider="openai",
        base_url=None,
        api_key="",
        provider_api_keys={"openai": ""},
        resolved_model_credential_id=str(uuid4()),
        middleware_configs=middleware,
    )
    catalog = await middleware_catalog(cfg, middleware)
    assert name in catalog and catalog[name]["model_id"] == str(selector.id)
    assert Decimal(str(catalog[name]["catalog"]["cost_per_output_token"])) == Decimal("0.000004")
    validate_middleware_model_routes(cfg)
    for invalid in (
        replace(cfg, resolved_model_credential_id=None),
        replace(cfg, resolved_model_credential_id="malformed"),
    ):
        assert not await middleware_catalog(invalid, middleware)
        with pytest.raises(MiddlewareModelCredentialRequiredError):
            validate_middleware_model_routes(invalid)


async def test_regular_chat_carries_a_reference_through_the_configured_gateway(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from dataclasses import replace

    from app.agent_runtime.runtime.models import _build_model_candidates
    from app.llm_authz import tokens
    from app.llm_gateway import credentials
    from app.llm_gateway.contracts import NullLedger, RouteCall, Ticket
    from app.llm_gateway.lifetime import model_lifetime
    from tests.agent_runtime.test_direct_stream_retry import _config
    from tests.llm_gateway.fakes import Provider

    reference = uuid4()
    settings_url = "https://openai.example.test"
    monkeypatch.setattr(settings, "llm_gateway_transport", "agentgateway")
    monkeypatch.setattr(settings, "llm_agentgateway_url", settings_url)
    monkeypatch.setattr(credentials, "PostgresLedger", lambda **_kwargs: NullLedger())
    wire = Provider("모델 응답").install(monkeypatch)

    async def issue(call: RouteCall, ticket: Ticket) -> str:
        assert call.route.credential_id == reference and call.route.api_key == ""
        return f"attempt-{ticket.attempt_id}"

    monkeypatch.setattr(tokens, "issue_token", issue)
    config = replace(
        _config(),
        provider="openai",
        model_id=str(uuid4()),
        base_url=None,
        api_key="",
        resolved_model_credential_id=str(reference),
        model_fallback_chain=None,
    )
    async with model_lifetime():
        [client] = _build_model_candidates(config)
        reply = await client.ainvoke("오늘 일정")
    assert reply.text == "모델 응답"
    assert wire.sent[0][0] == "openai.example.test"
    assert wire.sent[0][2]["authorization"].startswith("Bearer attempt-")


def test_compose_keeps_the_authorizer_and_gateway_on_separate_private_links() -> None:
    from pathlib import Path

    import yaml

    root = Path(__file__).resolve().parents[3]
    compose = yaml.safe_load((root / "docker-compose.yml").read_text())
    services = compose["services"]
    authz = services["llm-authz"]
    gateway = services["llm-gateway"]
    assert not authz.get("ports") and not gateway.get("ports")
    assert "default" not in authz["networks"]
    assert "llm_keys" in authz["networks"] and "llm_keys" in gateway["networks"]
    assert "llm_db" in authz["networks"] and "llm_db" in services["postgres"]["networks"]
    assert compose["networks"]["llm_db"]["internal"] is True
    for name, service in services.items():
        networks = service.get("networks", ())
        if name not in {"llm-gateway", "llm-authz"}:
            assert "llm_keys" not in networks, name
        if name not in {"postgres", "llm-authz"}:
            assert "llm_db" not in networks, name


@pytest.mark.parametrize(
    ("transport", "provider", "address", "force_direct"),
    [
        ("direct", "openai", None, False),
        ("agentgateway", "openai", "https://registered.example.test/v1", False),
        ("agentgateway", "openai_compatible", "https://internal.example.test/v1", False),
        ("agentgateway", "openai", None, True),
    ],
    ids=["local", "registered", "compatible", "explicit-direct"],
)
async def test_chat_key_rejects_expired_direct_routes_until_replacement(
    monkeypatch: pytest.MonkeyPatch,
    transport: str,
    provider: str,
    address: str | None,
    force_direct: bool,
) -> None:
    from app.credentials.tenant_encryption import seal

    monkeypatch.setattr(settings, "llm_gateway_transport", transport)
    model = SimpleNamespace(provider=provider, base_url=address)
    saved = Credential(
        id=uuid4(), scope="platform", definition_key=provider, is_system=True, status="active"
    )
    await seal(saved, {"api_key": "before-fixture", "base_url": address})
    assert (
        await credential_resolution.usable_chat_key(saved, model, direct=force_direct)
        == "before-fixture"
    )
    saved.expires_on = datetime.now(UTC).date() - timedelta(days=1)
    with pytest.raises(AppError) as denied:
        await credential_resolution.usable_chat_key(saved, model, direct=force_direct)
    assert denied.value.code == "credential_expired" and denied.value.status == 403
    assert (
        await credential_resolution.usable_chat_key(
            saved, model, direct=force_direct, redaction=True
        )
        == "before-fixture"
    )
    await seal(saved, {"api_key": "after-fixture", "base_url": address})
    saved.expires_on = None
    assert (
        await credential_resolution.usable_chat_key(saved, model, direct=force_direct)
        == "after-fixture"
    )
