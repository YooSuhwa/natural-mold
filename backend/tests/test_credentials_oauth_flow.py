from __future__ import annotations

import hashlib
import json
import uuid
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from httpx import AsyncClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.credentials import service as credential_service
from app.credentials.creation import CredentialCreation
from app.credentials.mutation_scope import CredentialPatch
from app.credentials.registry import registry
from app.models.credential_audit_log import CredentialAuditLog
from app.models.credential_oauth_state import CredentialOAuthState
from app.models.user import User
from tests.authz.unit_scope_fixture import create_test_credential, unit_context
from tests.conftest import TEST_USER_ID
from tests.oauth_browser import started_by


@pytest.fixture(autouse=True)
async def _ensure_test_user(db: AsyncSession) -> None:
    existing = await db.execute(select(User).where(User.id == TEST_USER_ID))
    if existing.scalar_one_or_none() is None:
        db.add(User(id=TEST_USER_ID, email="test@test.com", name="Test User", is_super_user=True))
        await db.commit()


@pytest.mark.asyncio
async def test_oauth_start_creates_persistent_state(
    db: AsyncSession,
    client: AsyncClient,
) -> None:
    cred = await create_test_credential(
        db,
        CredentialCreation(
            definition_key="mcp_oauth2",
            name="Atlassian",
            data={
                "server_url": "https://mcp.atlassian.com/v1/mcp/authv2",
                "use_dynamic_client_registration": False,
                "auth_url": "https://id.example/authorize",
                "access_token_url": "https://id.example/token",
                "client_id": "cid",
                "scope": "read:jira",
                "grant_type": "pkce",
                "authentication": "none",
            },
        ),
        unit_context(TEST_USER_ID),
    )
    await db.commit()

    response = await client.post(f"/api/oauth2-credential/auth/{cred.id}")

    assert response.status_code == 200
    url = response.json()["authorization_url"]
    assert "https://id.example/authorize" in url
    assert "code_challenge=" in url

    rows = (await db.execute(select(CredentialOAuthState))).scalars().all()
    assert len(rows) == 1
    assert rows[0].credential_id == cred.id
    assert rows[0].code_verifier


@pytest.mark.asyncio
async def test_oauth_start_audits_persisted_credential_payload(
    db: AsyncSession,
    client: AsyncClient,
) -> None:
    cred = await create_test_credential(
        db,
        CredentialCreation(
            definition_key="mcp_oauth2",
            name="Atlassian",
            data={
                "server_url": "https://mcp.atlassian.com/v1/mcp/authv2",
                "use_dynamic_client_registration": False,
                "auth_url": "https://id.example/authorize",
                "access_token_url": "https://id.example/token",
                "client_id": "cid",
                "grant_type": "pkce",
                "authentication": "none",
            },
        ),
        unit_context(TEST_USER_ID),
    )
    await db.commit()

    response = await client.post(f"/api/oauth2-credential/auth/{cred.id}")

    assert response.status_code == 200
    logs = (
        (
            await db.execute(
                select(CredentialAuditLog)
                .where(
                    CredentialAuditLog.credential_id == cred.id,
                    CredentialAuditLog.action == "update",
                )
                .order_by(CredentialAuditLog.created_at.desc())
            )
        )
        .scalars()
        .all()
    )
    assert logs
    assert logs[0].log_metadata == {
        "data_changed": True,
        "trigger": "oauth_start",
    }


@pytest.mark.asyncio
async def test_oauth_start_cleans_expired_and_consumed_states(
    db: AsyncSession,
    client: AsyncClient,
) -> None:
    cred = await create_test_credential(
        db,
        CredentialCreation(
            definition_key="mcp_oauth2",
            name="Atlassian",
            data={
                "server_url": "https://mcp.atlassian.com/v1/mcp/authv2",
                "use_dynamic_client_registration": False,
                "auth_url": "https://id.example/authorize",
                "access_token_url": "https://id.example/token",
                "client_id": "cid",
                "grant_type": "pkce",
                "authentication": "none",
            },
        ),
        unit_context(TEST_USER_ID),
    )
    now = datetime.now(UTC).replace(tzinfo=None)
    db.add_all(
        [
            CredentialOAuthState(
                state_hash="expired-state",
                credential_id=cred.id,
                user_id=TEST_USER_ID,
                redirect_uri="http://test/api/oauth2-credential/callback",
                origin="credential",
                expires_at=now - timedelta(minutes=1),
            ),
            CredentialOAuthState(
                state_hash="consumed-state",
                credential_id=cred.id,
                user_id=TEST_USER_ID,
                redirect_uri="http://test/api/oauth2-credential/callback",
                origin="credential",
                consumed_at=now,
                expires_at=now + timedelta(minutes=10),
            ),
        ]
    )
    await db.commit()

    response = await client.post(f"/api/oauth2-credential/auth/{cred.id}")

    assert response.status_code == 200
    state_hashes = {
        row.state_hash for row in (await db.execute(select(CredentialOAuthState))).scalars().all()
    }
    assert "expired-state" not in state_hashes
    assert "consumed-state" not in state_hashes
    assert len(state_hashes) == 1


@pytest.mark.asyncio
async def test_oauth_callback_consumes_state_and_stores_token(
    db: AsyncSession,
    client: AsyncClient,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    cred = await create_test_credential(
        db,
        CredentialCreation(
            definition_key="mcp_oauth2",
            name="Atlassian",
            data={
                "access_token_url": "https://id.example/token",
                "client_id": "cid",
                "authentication": "none",
            },
        ),
        unit_context(TEST_USER_ID),
    )
    raw_state = "state-raw"
    db.add(
        CredentialOAuthState(
            state_hash=hashlib.sha256(raw_state.encode()).hexdigest(),
            credential_id=cred.id,
            user_id=TEST_USER_ID,
            redirect_uri="http://test/api/oauth2-credential/callback",
            code_verifier="verifier",
            origin="credential",
            expires_at=datetime.now(UTC).replace(tzinfo=None) + timedelta(minutes=10),
        )
    )
    await db.commit()

    async def fake_pre_auth(data: dict[str, Any]) -> dict[str, Any]:
        assert data["authorization_code"] == "code-1"
        assert data["code_verifier"] == "verifier"
        return {
            "access_token": "fresh",
            "refresh_token": "refresh",
            "expires_at": 9999999999.0,
            "token_type": "Bearer",
        }

    definition = registry.require("mcp_oauth2")
    monkeypatch.setattr(definition, "pre_authentication", fake_pre_auth)
    started_by(client, raw_state)

    response = await client.get(
        "/api/oauth2-credential/callback",
        params={"code": "code-1", "state": raw_state},
    )

    assert response.status_code == 200
    assert "OAuth authorization completed" in response.text
    await db.refresh(cred)
    payload = credential_service.decrypt_data(cred.data_encrypted)
    assert payload["access_token"] == "fresh"
    assert payload["refresh_token"] == "refresh"
    assert payload.get("code_verifier") is None
    state_row = (await db.execute(select(CredentialOAuthState))).scalar_one()
    assert state_row.consumed_at is not None


@pytest.mark.parametrize(
    ("params", "reason"),
    [
        ({"error": "access_denied", "error_description": "<b>Private text</b>"}, "access_denied"),
        ({"error": "</script><script>alert(1)"}, "authorization_failed"),
        ({}, "authorization_failed"),
    ],
)
async def test_a_declined_sign_in_ends_once_and_tells_the_opener(
    db: AsyncSession, client: AsyncClient, params: dict[str, str], reason: str
) -> None:
    cred = await create_test_credential(
        db,
        CredentialCreation(definition_key="mcp_oauth2", name="Atlassian", data={"client_id": "c"}),
        unit_context(TEST_USER_ID),
    )
    credential_id = cred.id
    db.add(
        CredentialOAuthState(
            state_hash=hashlib.sha256(b"state-raw").hexdigest(),
            credential_id=credential_id,
            user_id=TEST_USER_ID,
            redirect_uri="http://test/api/oauth2-credential/callback",
            origin="credential",
            return_to="https://app.example",
            expires_at=datetime.now(UTC).replace(tzinfo=None) + timedelta(minutes=10),
        )
    )
    await db.commit()
    query = {**params, "state": "state-raw"}
    started_by(client, "state-raw")

    response = await client.get("/api/oauth2-credential/callback", params=query)

    assert response.status_code == 200
    assert (
        json.dumps(
            {
                "type": "moldy.oauth.failed",
                "credentialId": str(credential_id),
                "reason": reason,
            }
        )
        in response.text
    )
    assert '["https://app.example"]' in response.text
    assert "Private text" not in response.text and "alert(1)" not in response.text
    for spent in (query, {"code": "code-1", "state": "state-raw"}, {"error": "access_denied"}):
        again = await client.get("/api/oauth2-credential/callback", params=spent)
        assert again.status_code == 400
        assert "invalid or expired state" in again.text


@pytest.mark.asyncio
async def test_oauth_callback_rejects_cross_user_state(
    db: AsyncSession,
    client: AsyncClient,
) -> None:
    """A state token started by user A must not complete against user B's
    credential — the callback is unauthenticated, so this ownership check is
    the only thing stopping a stolen state from rewriting another user's
    credential (oauth_service.handle_callback)."""

    other_user_id = uuid.uuid4()
    db.add(User(id=other_user_id, email="other@test.com", name="Other", is_super_user=False))
    cred = await create_test_credential(
        db,
        CredentialCreation(
            definition_key="mcp_oauth2",
            name="Atlassian",
            data={
                "access_token_url": "https://id.example/token",
                "client_id": "cid",
                "authentication": "none",
            },
        ),
        unit_context(other_user_id),
    )
    raw_state = "cross-user-state"
    db.add(
        CredentialOAuthState(
            state_hash=hashlib.sha256(raw_state.encode()).hexdigest(),
            credential_id=cred.id,
            user_id=TEST_USER_ID,
            redirect_uri="http://test/api/oauth2-credential/callback",
            code_verifier="verifier",
            origin="credential",
            expires_at=datetime.now(UTC).replace(tzinfo=None) + timedelta(minutes=10),
        )
    )
    await db.commit()
    original_blob = cred.data_encrypted
    started_by(client, raw_state)

    response = await client.get(
        "/api/oauth2-credential/callback",
        params={"code": "code-1", "state": raw_state},
    )

    assert response.status_code == 403
    state_row = (await db.execute(select(CredentialOAuthState))).scalar_one()
    assert state_row.consumed_at is None
    await db.refresh(cred)
    assert cred.data_encrypted == original_blob


@pytest.mark.asyncio
async def test_update_preserves_oauth_tokens_for_mcp_oauth2(db: AsyncSession) -> None:
    cred = await create_test_credential(
        db,
        CredentialCreation(
            definition_key="mcp_oauth2",
            name="Atlassian",
            data={
                "server_url": "https://mcp.atlassian.com/v1/mcp/authv2",
                "access_token": "access",
                "refresh_token": "refresh",
                "expires_at": 9999999999.0,
                "client_id": "cid",
            },
        ),
        unit_context(TEST_USER_ID),
    )
    await db.commit()

    await credential_service.update(
        db,
        CredentialPatch(
            cred.id, TEST_USER_ID, data={"server_url": "https://mcp.atlassian.com/v1/mcp/authv2"}
        ),
        unit_context(TEST_USER_ID),
    )
    await db.commit()
    await db.refresh(cred)

    payload = credential_service.decrypt_data(cred.data_encrypted)
    assert payload["access_token"] == "access"
    assert payload["refresh_token"] == "refresh"
    assert payload["expires_at"] == 9999999999.0
    assert payload["client_id"] == "cid"


@pytest.mark.asyncio
async def test_update_drops_oauth_session_when_mcp_server_url_changes(
    db: AsyncSession,
) -> None:
    cred = await create_test_credential(
        db,
        CredentialCreation(
            definition_key="mcp_oauth2",
            name="Atlassian",
            data={
                "server_url": "https://mcp.atlassian.com/v1/mcp/authv2",
                "auth_url": "https://id.atlassian.com/authorize",
                "access_token_url": "https://id.atlassian.com/token",
                "client_id": "old-client",
                "client_secret": "old-secret",
                "access_token": "old-access",
                "refresh_token": "old-refresh",
                "expires_at": 9999999999.0,
            },
        ),
        unit_context(TEST_USER_ID),
    )
    await db.commit()

    await credential_service.update(
        db,
        CredentialPatch(
            cred.id, TEST_USER_ID, data={"server_url": "https://mcp.new.example/v1/mcp"}
        ),
        unit_context(TEST_USER_ID),
    )
    await db.commit()
    await db.refresh(cred)

    payload = credential_service.decrypt_data(cred.data_encrypted)
    assert payload["server_url"] == "https://mcp.new.example/v1/mcp"
    assert "client_id" not in payload
    assert "client_secret" not in payload
    assert "access_token" not in payload
    assert "refresh_token" not in payload
    assert "expires_at" not in payload


@pytest.mark.asyncio
@pytest.mark.parametrize("change", ["disabled", "edited", "disabled_during_exchange"])
async def test_oauth_popup_cannot_undo_a_later_change(
    db: AsyncSession, client: AsyncClient, monkeypatch: pytest.MonkeyPatch, change: str
) -> None:
    from unittest.mock import AsyncMock

    from app.routers import credential_oauth
    from tests.conftest import TestSession

    cred = await create_test_credential(
        db,
        CredentialCreation(
            definition_key="mcp_oauth2",
            name="Calendar",
            data={
                "client_id": "app",
                "auth_url": "https://id.example/authorize",
                "access_token_url": "https://id.example/token",
            },
        ),
        unit_context(TEST_USER_ID),
    )
    await db.commit()
    cid = cred.id
    started = await client.post(f"/api/oauth2-credential/auth/{cid}")
    assert started.status_code == 200
    await db.refresh(cred)
    original = cred.data_encrypted
    check = AsyncMock()
    monkeypatch.setattr(credential_oauth, "request_checks_after_change", check)

    async def change_connection() -> None:
        async with TestSession() as other:
            row = await other.get_one(type(cred), cid)
            if change == "edited":
                row.name = "Different account"
            else:
                row.status = "disabled"
            await other.commit()

    if change != "disabled_during_exchange":
        await change_connection()

    async def exchange(data: dict[str, Any]) -> dict[str, Any]:
        if change == "disabled_during_exchange":
            await change_connection()
        return {"access_token": "unexpected"}

    grant = AsyncMock(side_effect=exchange)
    monkeypatch.setattr(registry.require("mcp_oauth2"), "pre_authentication", grant)
    response = await client.get(
        "/api/oauth2-credential/callback", params={"code": "test", "state": started.json()["state"]}
    )
    assert response.status_code == 400
    await db.refresh(cred)
    assert cred.status == ("active" if change == "edited" else "disabled")
    assert cred.data_encrypted == original
    assert grant.await_count == int(change == "disabled_during_exchange")
    check.assert_not_awaited()
    assert (await db.execute(select(CredentialOAuthState))).scalar_one().consumed_at is not None


@pytest.mark.asyncio
@pytest.mark.parametrize("grant", ["offline", "missing_refresh", "partial", "refused"])
async def test_google_workspace_reconnect_exchanges_code_and_replaces_revoked_token(
    db: AsyncSession, client: AsyncClient, monkeypatch: pytest.MonkeyPatch, grant: str
) -> None:
    import importlib
    from urllib.parse import parse_qs, urlsplit

    import httpx

    cred = await create_test_credential(
        db,
        CredentialCreation(
            definition_key="google_workspace_oauth2",
            name="Workspace",
            data={
                "client_id": "app",
                "client_secret": "test",
                "refresh_token": "revoked",
            },
        ),
        unit_context(TEST_USER_ID),
    )
    cred.status = "auth_needed"
    await db.commit()
    started = await client.post(f"/api/oauth2-credential/auth/{cred.id}")
    assert started.status_code == 200
    url = urlsplit(started.json()["authorization_url"])
    assert url.hostname == "accounts.google.com"
    query = parse_qs(url.query)
    assert query["access_type"] == ["offline"] and query["prompt"] == ["consent"]
    assert query["code_challenge_method"] == ["S256"]
    assert "https://www.googleapis.com/auth/gmail.send" in query["scope"][0].split()

    def provider(request: httpx.Request) -> httpx.Response:
        assert str(request.url) == "https://oauth2.googleapis.com/token"
        form = parse_qs(request.content.decode())
        assert form["grant_type"] == ["authorization_code"]
        assert form["code"] == ["new-code"] and form["redirect_uri"] == query["redirect_uri"]
        assert form["code_verifier"] and "refresh_token" not in form
        if grant == "refused":
            return httpx.Response(400, json={"error": "invalid_grant"})
        if grant == "missing_refresh":
            return httpx.Response(200, json={"access_token": "fresh"})
        if grant == "partial":
            return httpx.Response(
                200, json={"access_token": "fresh", "refresh_token": "rotated", "scope": "openid"}
            )
        return httpx.Response(200, json={"access_token": "fresh", "refresh_token": "rotated"})

    google = importlib.import_module("app.credentials.definitions.google_workspace_oauth2")
    monkeypatch.setattr(
        google,
        "outbound_http_client",
        lambda **kw: AsyncClient(transport=httpx.MockTransport(provider)),
    )
    response = await client.get(
        "/api/oauth2-credential/callback", params={"code": "new-code", "state": query["state"][0]}
    )
    await db.refresh(cred)
    payload = credential_service.decrypt_data(cred.data_encrypted)
    if grant != "offline":
        assert response.status_code == 400
        assert cred.status == "auth_needed"
        assert payload["refresh_token"] == "revoked"
        return
    assert response.status_code == 200
    assert cred.status == "active"
    assert (payload["access_token"], payload["refresh_token"]) == ("fresh", "rotated")
    assert "authorization_code" not in payload and "code_verifier" not in payload
