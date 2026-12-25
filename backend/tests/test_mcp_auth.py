from __future__ import annotations

import time
from typing import Any

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.credentials import service as credential_service
from app.credentials.creation import CredentialCreation
from app.credentials.registry import registry
from app.mcp.auth import connection_headers, resolve_mcp_auth
from app.models.user import User
from tests.authz.unit_scope_fixture import create_test_credential, unit_context
from tests.conftest import TEST_USER_ID


@pytest.fixture(autouse=True)
async def _ensure_test_user(db: AsyncSession) -> None:
    existing = await db.execute(select(User).where(User.id == TEST_USER_ID))
    if existing.scalar_one_or_none() is None:
        db.add(User(id=TEST_USER_ID, email="test@test.com", name="Test User"))
        await db.commit()


@pytest.mark.asyncio
async def test_resolve_mcp_auth_injects_http_bearer_header(db: AsyncSession) -> None:
    cred = await create_test_credential(
        db,
        CredentialCreation(definition_key="http_bearer", name="Bearer", data={"token": "T-123"}),
        unit_context(TEST_USER_ID),
    )
    await db.commit()

    resolved = await resolve_mcp_auth(db, credential_id=cred.id, user_id=TEST_USER_ID)

    assert resolved.credentials == {"token": "T-123"}
    assert resolved.headers == {"Authorization": "Bearer T-123"}


@pytest.mark.asyncio
async def test_resolve_mcp_auth_refreshes_expired_oauth_and_persists(
    db: AsyncSession,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    cred = await create_test_credential(
        db,
        CredentialCreation(
            definition_key="mcp_oauth2",
            name="Atlassian",
            data={
                "access_token": "old",
                "refresh_token": "refresh",
                "expires_at": time.time() - 100,
                "access_token_url": "https://issuer.example/token",
                "client_id": "cid",
                "authentication": "none",
            },
        ),
        unit_context(TEST_USER_ID),
    )
    await db.commit()

    async def fake_refresh(credentials: dict[str, Any]) -> dict[str, Any]:
        return {
            "access_token": "fresh",
            "refresh_token": credentials["refresh_token"],
            "expires_at": time.time() + 3600,
        }

    definition = registry.require("mcp_oauth2")
    monkeypatch.setattr(definition, "pre_authentication", fake_refresh)

    resolved = await resolve_mcp_auth(db, credential_id=cred.id, user_id=TEST_USER_ID)

    assert resolved.headers == {"Authorization": "Bearer fresh"}
    await db.refresh(cred)
    payload = credential_service.decrypt_data(cred.data_encrypted)
    assert payload["access_token"] == "fresh"


@pytest.mark.asyncio
@pytest.mark.parametrize("stored_status", ["disabled", "expired"])
async def test_resolve_mcp_auth_names_the_state_of_a_credential_the_user_turned_off(
    db: AsyncSession, stored_status: str
) -> None:
    cred = await create_test_credential(
        db,
        CredentialCreation(
            definition_key="mcp_oauth2",
            name="Turned off",
            data={
                "access_token": "old",
                "refresh_token": "refresh",
                "expires_at": time.time() - 100,
                "access_token_url": "https://issuer.example/token",
                "client_id": "cid",
                "authentication": "none",
            },
        ),
        unit_context(TEST_USER_ID),
    )
    cred.status = stored_status
    await db.commit()

    resolved = await resolve_mcp_auth(db, credential_id=cred.id, user_id=TEST_USER_ID)

    assert (resolved.status, resolved.credentials) == ("unusable", None)
    assert resolved.error == "이 자격증명은 비활성 또는 만료 상태라 사용할 수 없어요."


@pytest.mark.parametrize(
    ("static", "sent"),
    [
        ({}, {"X-Service-Key": "secret"}),
        ({"x-service-key": ""}, {"X-Service-Key": "secret"}),
        (
            {"x-service-key": "Token {{ $credentials.api_key }}", "X-Team": "a"},
            {"x-service-key": "Token secret", "X-Team": "a"},
        ),
    ],
)
def test_an_api_key_goes_into_the_header_its_credential_names(
    static: dict[str, str], sent: dict[str, str]
) -> None:
    values = {"header_name": "X-Service-Key", "api_key": "secret"}

    assert connection_headers("http_api_key", static, values) == sent
