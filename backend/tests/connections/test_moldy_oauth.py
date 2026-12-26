"""The new profile flow shares the existing callback and credential storage."""

from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Any
from unittest.mock import AsyncMock
from uuid import UUID

import httpx
import pytest
from httpx import AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession

from app.credentials import oauth_service, registry
from app.models.connection_profile import ConnectionProfile
from app.models.credential import Credential
from tests.authz.d04_support import seed_scope
from tests.authz.test_f04_credential_bindings import _per_user_tool
from tests.connections.versions import connection_headers

GOOGLE = "google_workspace_oauth2"
CALLBACK = "/api/oauth2-credential/callback"
START = "/api/connections/start"


@pytest.fixture(autouse=True)
async def _setup(db: AsyncSession, monkeypatch: pytest.MonkeyPatch) -> None:
    await seed_scope(db)

    async def exchange(values: dict[str, Any]) -> dict[str, Any]:
        assert values["authorization_code"] == "response"
        assert values["code_verifier"] and values["client_id"] == "fake-client"
        return {"access_token": "access-fixture", "refresh_token": "refresh-fixture"}

    monkeypatch.setattr(registry.require(GOOGLE), "pre_authentication", exchange)


@pytest.fixture
def revocation(monkeypatch: pytest.MonkeyPatch) -> AsyncMock:
    post = AsyncMock(return_value=httpx.Response(200))

    @asynccontextmanager
    async def outbound(**options: Any) -> AsyncIterator[Any]:
        assert options["timeout"] > 0 and options["https_only"]
        transport = AsyncMock()
        transport.post = post
        yield transport

    monkeypatch.setattr(oauth_service, "outbound_http_client", outbound)
    return post


async def _start(
    client: AsyncClient, resource: str | None = None, *, label: str = "Inbox"
) -> dict[str, Any]:
    payload: dict[str, Any] = {"definition_key": GOOGLE, "label": label}
    if resource:
        payload["resource"] = {"type": "tool", "id": resource}
    form = await client.post(START, json=payload, headers=await connection_headers(client))
    assert form.status_code == 200, form.text
    start = form.json()
    assert start["kind"] == "form"
    assert {item["name"] for item in start["fields"]} == {"client_id", "client_secret"}
    cid = start["connection_id"]
    redirect = await client.post(
        f"/api/connections/{cid}/complete",
        json={"data": {"client_id": "fake-client", "client_secret": "secret-fixture"}},
        headers=await connection_headers(client),
    )
    assert redirect.status_code == 200, redirect.text
    assert "secret-fixture" not in redirect.text
    result = redirect.json()
    assert result["kind"] == "redirect" and result["connection_id"] == cid
    assert result["state"] in result["authorization_url"]
    assert result["authorization_url"].startswith("https://accounts.google.com/")
    return result


async def _complete(client: AsyncClient, started: dict[str, Any]) -> None:
    state = started["state"]
    params = {"state": state, "code": "response"}
    assert (await client.get("/api/connections/oauth/callback", params=params)).status_code == 400
    result = await client.get(CALLBACK, params=params)
    assert result.status_code == 200, result.text
    assert "moldy.oauth.completed" in result.text and "credentialId" in result.text
    assert started["connection_id"] in result.text and "connectionId" in result.text
    assert "refresh-fixture" not in result.text and "access-fixture" not in result.text
    assert (await client.get(CALLBACK, params=params)).status_code == 400


@pytest.mark.parametrize("status", [200, 503])
async def test_moldy_reconnect_and_google_revocation(
    client: AsyncClient, db: AsyncSession, revocation: AsyncMock, status: int
) -> None:
    start = await _start(client)
    cid = start["connection_id"]
    path = f"/api/connections/{cid}"
    assert (await client.get(path)).json()["status"] == "auth_needed"
    await _complete(client, start)
    assert (await client.get(path)).json()["status"] == "active"
    profile = await db.get_one(ConnectionProfile, UUID(cid))
    original = profile.credential_id
    assert original is not None
    again = await client.post(
        path + "/reconnect",
        json={"scopes": ["calendar.read"]},
        headers=await connection_headers(client),
    )
    assert again.status_code == 200, again.text
    assert again.json()["state"] != start["state"]
    await _complete(client, again.json())
    await db.refresh(profile)
    assert profile.credential_id == original
    revocation.return_value = httpx.Response(status)
    removed = await client.delete(path, headers=await connection_headers(client))
    assert removed.json() == {"revoked_upstream": status == 200}
    revocation.assert_awaited_once_with(
        "https://oauth2.googleapis.com/revoke", data={"token": "refresh-fixture"}
    )
    stored = await db.get_one(Credential, original)
    assert stored.status == ("auth_needed" if status == 200 else "active")


async def test_oauth_cancellation_and_superseded_popup_never_replace_a_later_account(
    client: AsyncClient,
) -> None:
    first = await _start(client)
    path = f"/api/connections/{first['connection_id']}"
    next_popup = await client.post(
        path + "/reconnect", json={}, headers=await connection_headers(client)
    )
    rejected = await client.get(CALLBACK, params={"state": first["state"], "code": "response"})
    assert rejected.status_code == 400
    refusal = await client.get(
        CALLBACK, params={"state": next_popup.json()["state"], "error": "denied"}
    )
    assert "moldy.oauth.failed" in refusal.text
    assert first["connection_id"] in refusal.text
    assert (await client.get(path)).json()["status"] == "auth_needed"


async def test_oauth_binds_after_approval_and_never_revokes_a_credential_in_use(
    client: AsyncClient, db: AsyncSession, revocation: AsyncMock
) -> None:
    tool = await _per_user_tool(db, definition="gmail_send")
    started = await _start(client, str(tool.id))
    path = f"/api/connections/{started['connection_id']}"
    assert (await client.get(path)).json()["used_by"] == []
    await _complete(client, started)
    binding = (await client.get(path)).json()["used_by"]
    assert binding[0]["resource_id"] == str(tool.id)
    blocked = await client.delete(path, headers=await connection_headers(client))
    assert blocked.status_code == 409
    assert blocked.json()["error"]["details"]["resources"] == binding
    revocation.assert_not_awaited()


async def test_existing_oauth_route_activates_the_linked_profile(
    client: AsyncClient, db: AsyncSession
) -> None:
    pending = await _start(client)
    row = await db.get_one(ConnectionProfile, UUID(pending["connection_id"]))
    assert row.status == "auth_needed"
    direct = await client.post(f"/api/oauth2-credential/auth/{row.credential_id}", json={})
    assert direct.status_code == 200, direct.text
    result = await client.get(
        CALLBACK, params={"state": direct.json()["state"], "code": "response"}
    )
    assert "moldy.oauth.completed" in result.text
    await db.refresh(row)
    assert row.status == "active"
    stale = await client.get(CALLBACK, params={"state": pending["state"], "code": "response"})
    assert stale.status_code == 400


async def test_authorization_does_not_replace_an_account_chosen_in_another_tab(
    client: AsyncClient, db: AsyncSession
) -> None:
    tool = await _per_user_tool(db, definition="gmail_send")
    first = await _start(client)
    await _complete(client, first)
    pending = await _start(client, str(tool.id), label="New account")
    binding = f"/api/credential-bindings/tool/{tool.id}"
    selection = await client.put(
        binding,
        json={"profile_id": first["connection_id"]},
        headers=await connection_headers(client),
    )
    assert selection.status_code == 200, selection.text
    callback = await client.get(CALLBACK, params={"state": pending["state"], "code": "response"})
    assert callback.status_code == 400
    original = (await client.get(f"/api/connections/{first['connection_id']}")).json()
    assert original["used_by"][0]["is_default"]
    unconfirmed = (await client.get(f"/api/connections/{pending['connection_id']}")).json()
    assert unconfirmed["status"] == "auth_needed"
    assert not unconfirmed["used_by"]
