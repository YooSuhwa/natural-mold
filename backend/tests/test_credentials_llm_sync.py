"""Saved keys are read per authorized use, never copied to environment defaults."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from unittest.mock import AsyncMock

import pytest
from httpx import AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession

from app.agent_runtime.model_factory import PROVIDER_API_KEY_MAP
from app.authz.platform_scope import PlatformScope
from app.config import settings
from app.credentials.creation import CredentialCreation
from app.models.system_llm_setting import SystemLlmSetting
from app.models.user import User
from app.services import system_credential_resolver as resolver
from tests.authz.unit_scope_fixture import create_test_credential, unit_context
from tests.conftest import TEST_USER_ID


@pytest.fixture(autouse=True)
async def _isolated(db: AsyncSession, monkeypatch: pytest.MonkeyPatch):
    if await db.get(User, TEST_USER_ID) is None:
        db.add(User(id=TEST_USER_ID, email="fixture@example.test", name="Test User"))
        await db.commit()
    monkeypatch.setattr(settings, "llm_gateway_transport", "direct")
    for key in PROVIDER_API_KEY_MAP:
        monkeypatch.setitem(PROVIDER_API_KEY_MAP, key, "")


@pytest.mark.parametrize(
    ("definition", "provider"),
    [("anthropic", "anthropic"), ("google_genai", "google"), ("openai", "openai")],
)
async def test_system_credentials_obey_scope_priority_expiry_and_deletion(
    db: AsyncSession, monkeypatch: pytest.MonkeyPatch, definition: str, provider: str
) -> None:
    await create_test_credential(
        db,
        CredentialCreation(
            definition_key=definition, name="personal", data={"api_key": "personal-fixture"}
        ),
        unit_context(TEST_USER_ID),
    )
    await db.commit()
    assert await resolver.resolve_system_api_key(db, provider) is None
    saved = await create_test_credential(
        db,
        CredentialCreation(
            definition_key=definition, name="system", data={"api_key": "saved-fixture"}
        ),
        PlatformScope(),
    )
    await db.commit()
    monkeypatch.setitem(PROVIDER_API_KEY_MAP, provider, "deployment-fixture")
    assert await resolver.resolve_system_api_key(db, provider) == "deployment-fixture"
    monkeypatch.setattr(settings, "llm_gateway_transport", "agentgateway")
    assert await resolver.resolve_system_api_key(db, provider) == "saved-fixture"
    saved.expires_on = datetime.now(UTC).date() - timedelta(days=1)
    await db.commit()
    assert await resolver.resolve_system_api_key(db, provider) is None
    assert PROVIDER_API_KEY_MAP[provider] == "deployment-fixture"
    await db.delete(saved)
    await db.commit()
    assert await resolver.resolve_system_api_key(db, provider) is None


async def test_system_role_defers_official_chat_but_direct_jobs_open_saved_key(
    db: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    saved = await create_test_credential(
        db,
        CredentialCreation(
            definition_key="openai", name="fixture", data={"api_key": "saved-fixture"}
        ),
        PlatformScope(),
    )
    db.add(SystemLlmSetting(role="text_primary", credential_id=saved.id, model_name="fixture-chat"))
    db.add(SystemLlmSetting(role="image", credential_id=saved.id, model_name="fixture-image"))
    await db.commit()
    monkeypatch.setattr(settings, "llm_gateway_transport", "agentgateway")
    opened = AsyncMock(wraps=resolver.open_values)
    monkeypatch.setattr(resolver, "open_values", opened)
    chat = await resolver.resolve_system_model(db, "text_primary", tenant_id=None)
    assert chat.credential_id == saved.id and chat.api_key == ""
    opened.assert_not_awaited()
    direct = await resolver.resolve_system_model(
        db, "text_primary", tenant_id=None, force_direct=True
    )
    assert direct.api_key == "saved-fixture"
    image = await resolver.resolve_system_model(db, "image", tenant_id=None)
    assert image.api_key == "saved-fixture"
    assert not PROVIDER_API_KEY_MAP["openai"]


@pytest.mark.parametrize("definition", ["anthropic", "http_bearer"])
async def test_user_key_crud_never_changes_process_default_and_date_can_be_cleared(
    client: AsyncClient,
    definition: str,
) -> None:
    expires_on = (datetime.now(UTC).date() + timedelta(days=30)).isoformat()
    payload = (
        {"token": "private-fixture"}
        if definition == "http_bearer"
        else {"api_key": "private-fixture"}
    )
    result = await client.post(
        "/api/credentials",
        json={
            "name": "fixture",
            "definition_key": definition,
            "data": payload,
            "expires_on": expires_on,
        },
    )
    assert result.status_code == 201, result.text
    assert result.json()["expires_on"] == expires_on
    assert not any(PROVIDER_API_KEY_MAP.values())
    path = f"/api/credentials/{result.json()['id']}"
    updated = await client.patch(
        path,
        headers={"If-Match": result.headers["etag"]},
        json={"data": {next(iter(payload)): "rotated-fixture"}},
    )
    assert updated.status_code == 200, updated.text
    assert updated.json()["expires_on"] == expires_on
    assert not any(PROVIDER_API_KEY_MAP.values())
    cleared = await client.patch(
        path, headers={"If-Match": updated.headers["etag"]}, json={"expires_on": None}
    )
    assert cleared.status_code == 200, cleared.text
    assert cleared.json()["expires_on"] is None
    assert (await client.get(path)).json()["expires_on"] is None
    assert (await client.delete(path)).status_code == 204
    assert not any(PROVIDER_API_KEY_MAP.values())


async def test_decryption_failure_cannot_reuse_an_earlier_key(
    db: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    await create_test_credential(
        db,
        CredentialCreation(
            definition_key="openai", name="fixture", data={"api_key": "saved-fixture"}
        ),
        PlatformScope(),
    )
    await db.commit()
    assert await resolver.resolve_system_api_key(db, "openai") == "saved-fixture"
    with monkeypatch.context() as outage:
        outage.setattr(resolver, "open_values", AsyncMock(side_effect=ValueError("failed")))
        assert await resolver.resolve_system_api_key(db, "openai") is None
        assert not PROVIDER_API_KEY_MAP["openai"]
    assert await resolver.resolve_system_api_key(db, "openai") == "saved-fixture"
    assert not PROVIDER_API_KEY_MAP["openai"]


async def test_a_key_set_to_expire_soon_is_visible_immediately_and_hidden_after_renewal(
    client: AsyncClient,
) -> None:
    created = await client.post(
        "/api/credentials",
        json={
            "name": "월간 보고",
            "definition_key": "openai",
            "data": {"api_key": "notice-fixture"},
        },
    )
    assert created.status_code == 201, created.text
    key = created.json()["id"]
    end = (datetime.now(UTC).date() + timedelta(days=7)).isoformat()
    route = f"/api/credentials/{key}"
    patch = await client.patch(
        route, headers={"If-Match": created.headers["etag"]}, json={"expires_on": end}
    )
    assert patch.status_code == 200, patch.text
    response = await client.get("/api/notifications")
    assert response.status_code == 200, response.text
    notices = [
        item for item in response.json()["items"] if (item.get("target") or {}).get("id") == key
    ]
    assert notices, "warn the key owner as soon as an imminent expiry date is saved"
    notice = notices[0]
    assert notice["payload"]["expires_on"] == end
    assert notice["target"]["name"] == "월간 보고"
    assert "notice-fixture" not in response.text
    assert (
        await client.patch(
            route, headers={"If-Match": patch.headers["etag"]}, json={"expires_on": None}
        )
    ).status_code == 200
    updated = (await client.get("/api/notifications")).json()["items"]
    assert not any(item.get("payload", {}).get("expires_on") == end for item in updated)


async def test_guardrail_environment_key_is_independent_of_worker_provider_defaults(
    db: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    from app.guardrails import model_settings

    monkeypatch.setattr(settings, "llm_gateway_transport", "agentgateway")
    monkeypatch.setitem(PROVIDER_API_KEY_MAP, "openai", "provider-fixture")
    monkeypatch.setattr(settings, "guardrail_pii_model_url", "http://detector.invalid")
    monkeypatch.setattr(settings, "guardrail_pii_model_api_key", "detector-fixture")
    selected = await model_settings.load(db)
    assert selected.enabled and selected.api_key == "detector-fixture"
    assert await resolver.resolve_system_api_key(db, "openai") is None
    monkeypatch.setattr(settings, "guardrail_pii_model_url", "")
    assert not (await model_settings.load(db)).enabled
