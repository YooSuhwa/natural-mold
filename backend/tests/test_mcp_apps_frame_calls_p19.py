"""MCP Apps, stage 5 (5-A3), the frame's calls: with the card flag on, an open frame never
reaches its MCP server with a credential that is not usable, and its calls answer with the
requirement its restore answers with, so the host shows the card. With the flag off the
viewer's missing connection answers without a requirement and the calls are as before."""

from __future__ import annotations

import time
from unittest.mock import AsyncMock

import httpx
import pytest
from httpx import ASGITransport, AsyncClient, Response
from sqlalchemy.ext.asyncio import AsyncSession

from app.authz.company_catalog import CREDENTIAL_ORGS_KEY, with_designation
from app.config import settings
from app.credentials import tenant_encryption
from app.credentials.registry import registry
from app.models.credential import Credential
from app.models.mcp_server import McpServer
from app.models.organization import Tenant
from app.services import mcp_apps_service
from tests.authz.e01_support import add_credential
from tests.authz.e07_support import credential as company_credential
from tests.authz.f05_support import bind, secret
from tests.authz.unit_scope_fixture import TEST_ORG_ID, TEST_TENANT_ID
from tests.conftest import TEST_USER_ID
from tests.test_mcp_apps_router import _app_for_session
from tests.test_mcp_apps_service import SeededMcpApp
from tests.test_mcp_apps_service import _seed as seed_mcp_app

RESOURCE = "ui://weather/dashboard"
HTML = "<!doctype html><title>Weather</title>"
CALLS = {
    "mcp-apps/read-resource": {"uri": RESOURCE},
    "resources/read": {"uri": RESOURCE},
    "tools/call": {"name": "refresh_weather", "arguments": {}},
}
UNAVAILABLE = {"code": "mcp_app_auth_unavailable", "message": "MCP authentication is unavailable"}


def _card(monkeypatch: pytest.MonkeyPatch, enabled: bool) -> None:
    monkeypatch.setattr(settings, "tool_connection_card_enabled", enabled)


def _mcp(monkeypatch: pytest.MonkeyPatch) -> dict[str, AsyncMock]:
    """The MCP server the frame's calls reach, and the credential opening before them."""
    reached = {
        "resolve_mcp_auth": AsyncMock(side_effect=mcp_apps_service.resolve_mcp_auth),
        "read_mcp_resource_once": AsyncMock(
            return_value={
                "success": True,
                "contents": [
                    {"uri": RESOURCE, "mimeType": "text/html;profile=mcp-app", "text": HTML}
                ],
            }
        ),
        "call_mcp_tool_once": AsyncMock(
            return_value={"success": True, "content": [{"type": "text", "text": "Sunny"}]}
        ),
    }
    for name, fake in reached.items():
        monkeypatch.setattr(mcp_apps_service, name, fake)
    return reached


async def _requests(db: AsyncSession, seeded: SeededMcpApp) -> dict[str, Response]:
    """The widget restore (GET), then the host's resource load and the frame's resource
    read and tool call (POST)."""
    url = f"/api/conversations/{seeded.conversation.id}/runs/{seeded.run.id}/mcp-apps/tool-call-1"
    app = _app_for_session(db, bypass_csrf=True)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        out = {"restore": await client.get(url, params={"binding_id": str(seeded.binding_id)})}
        for method, params in CALLS.items():
            out[method] = await client.post(url, json={"method": method, "params": params})
    return out


async def _server(db: AsyncSession, seeded: SeededMcpApp) -> McpServer:
    server = await db.get(McpServer, seeded.server.id)
    assert server is not None
    return server


@pytest.mark.parametrize("own", [None, "expired", "disabled"])
async def test_with_the_card_flag_off_a_missing_own_connection_answers_without_a_requirement(
    db: AsyncSession, monkeypatch: pytest.MonkeyPatch, own: str | None
) -> None:
    """A per-user server without the viewer's binding, or with their own bound credential
    not usable: the restore and the frame's calls answer 409 with the code and message."""
    _card(monkeypatch, False)
    reached = _mcp(monkeypatch)
    seeded = await seed_mcp_app(db)
    server = await _server(db, seeded)
    server.credential_mode, server.credential_definition_key = "per_user", "http_bearer"
    await db.commit()
    if own is not None:
        credential = await secret(db, TEST_USER_ID, "own-per-user-token")
        await bind(db, TEST_USER_ID, "mcp_server", server.id, credential)
        credential.status = own
        await db.commit()

    error = {
        "code": "credential_binding_required",
        "message": "connect your own account to this server",
    }
    for response in (await _requests(db, seeded)).values():
        assert response.status_code == 409
        assert response.json() == {"error": {**error, "details": error}}
    for fake in reached.values():
        fake.assert_not_awaited()


async def _own_shared(
    db: AsyncSession, seeded: SeededMcpApp, status: str, definition_key: str = "http_bearer"
) -> Credential:
    """The server uses the viewer's own private credential (shared mode), set to ``status``;
    its values still authenticate (an OAuth access token that has not expired)."""
    own = await add_credential(db, owner=TEST_USER_ID, definition_key=definition_key)
    values = {"token": "own-shared-token", "access_token": "own-shared-token"}
    await tenant_encryption.seal(own, {**values, "expires_at": time.time() + 3600}, db=db)
    server = await _server(db, seeded)
    server.credential_id, own.status = own.id, status
    await db.commit()
    return own


@pytest.mark.parametrize("status", ["disabled", "expired"])
@pytest.mark.parametrize(
    ("definition_key", "kind"), [("http_bearer", "api_key"), ("mcp_oauth2", "oauth")]
)
async def test_an_open_frame_never_reaches_its_server_with_the_viewers_unusable_credential(
    db: AsyncSession,
    monkeypatch: pytest.MonkeyPatch,
    status: str,
    definition_key: str,
    kind: str,
) -> None:
    """The frame's calls answer as the restore does, asking the viewer to reconnect their
    own credential, without opening or refreshing it or calling the MCP server."""
    _card(monkeypatch, True)
    reached = _mcp(monkeypatch)
    seeded = await seed_mcp_app(db)
    own = await _own_shared(db, seeded, status, definition_key)

    responses = await _requests(db, seeded)
    restored = responses["restore"].json()["error"]
    for response in responses.values():
        assert response.status_code == 403
        error = response.json()["error"]
        assert error["code"] == "mcp_app_auth_unavailable"
        assert error["details"]["connection"] == restored["details"]["connection"]
    [req] = restored["details"]["connection"]["requirements"]
    assert (req["reason"], req["connect"]["kind"], req["fixable_by"]) == ("expired", kind, "me")
    assert (req["connect"]["credential_id"], req["connect"]["definition_key"]) == (
        str(own.id),
        definition_key,
    )
    assert (req["resource"]["name"], req["tool_names"], req["phase"]) == (
        "Weather",
        ["weather"],
        "in_run",
    )
    assert "subject_user_id" not in req
    for fake in reached.values():
        fake.assert_not_awaited()


async def test_a_temporary_refresh_failure_answers_the_frame_with_the_temporary_requirement(
    db: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The viewer's own OAuth token is due and its provider answers 503: the frame's calls
    ask for nothing to reconnect, the credential stays active and the server is not
    reached; the restore, which never refreshes, still answers."""
    _card(monkeypatch, True)
    reached = _mcp(monkeypatch)

    async def provider_down(credentials: dict[str, object]) -> dict[str, object]:
        request = httpx.Request("POST", "https://issuer.example/token")
        raise httpx.HTTPStatusError(
            "503 from provider", request=request, response=httpx.Response(503, request=request)
        )

    monkeypatch.setattr(registry.require("mcp_oauth2"), "pre_authentication", provider_down)
    seeded = await seed_mcp_app(db)
    own = await _own_shared(db, seeded, "active", "mcp_oauth2")
    await tenant_encryption.seal(
        own,
        {
            "access_token": "own-shared-token",
            "refresh_token": "own-refresh",
            "expires_at": time.time() - 100,
            "access_token_url": "https://issuer.example/token",
            "client_id": "cid",
            "authentication": "none",
        },
        db=db,
    )
    await db.commit()

    responses = await _requests(db, seeded)
    assert responses.pop("restore").status_code == 200
    for response in responses.values():
        assert response.status_code == 403
        error = response.json()["error"]
        assert error["code"] == "mcp_app_auth_unavailable"
        [req] = error["details"]["connection"]["requirements"]
        assert (req["reason"], req["connect"]["kind"], req["fixable_by"]) == (
            "transient",
            "none",
            "me",
        )
    await db.refresh(own)
    assert own.status == "active"
    reached["read_mcp_resource_once"].assert_not_awaited()
    reached["call_mcp_tool_once"].assert_not_awaited()


@pytest.mark.parametrize("status", ["disabled", "expired"])
@pytest.mark.parametrize("definition_key", ["http_bearer", "mcp_oauth2"])
async def test_with_the_card_flag_off_the_frames_calls_with_the_viewers_credential_are_as_before(
    db: AsyncSession, monkeypatch: pytest.MonkeyPatch, status: str, definition_key: str
) -> None:
    """The restore refuses without a requirement, and the frame's calls still reach the
    server with the credential, as on main."""
    _card(monkeypatch, False)
    reached = _mcp(monkeypatch)
    seeded = await seed_mcp_app(db)
    await _own_shared(db, seeded, status, definition_key)

    responses = await _requests(db, seeded)
    restored = responses.pop("restore")
    assert (restored.status_code, restored.json()["error"]["details"]) == (403, UNAVAILABLE)
    assert [response.status_code for response in responses.values()] == [200, 200, 200]
    assert responses["mcp-apps/read-resource"].json()["html"] == HTML
    assert responses["resources/read"].json()["contents"][0]["text"] == HTML
    assert responses["tools/call"].json()["content"] == [{"type": "text", "text": "Sunny"}]
    assert reached["resolve_mcp_auth"].await_count == 3
    assert reached["read_mcp_resource_once"].await_count == 2
    reached["call_mcp_tool_once"].assert_awaited_once()


@pytest.mark.parametrize("enabled", [True, False])
async def test_a_company_credential_that_is_not_usable_is_refused_without_a_requirement(
    db: AsyncSession, monkeypatch: pytest.MonkeyPatch, enabled: bool
) -> None:
    """The designated company key works while active; once it is not, the restore and the
    frame's calls are refused with nothing for the viewer to connect."""
    _card(monkeypatch, enabled)
    reached = _mcp(monkeypatch)
    seeded = await seed_mcp_app(db)
    company = await company_credential(db, tenant_id=TEST_TENANT_ID)
    tenant = await db.get(Tenant, TEST_TENANT_ID)
    assert tenant is not None
    tenant.settings = with_designation(
        tenant.settings, CREDENTIAL_ORGS_KEY, company.id, [TEST_ORG_ID]
    )
    (await _server(db, seeded)).credential_id = company.id
    await db.commit()
    working = await _requests(db, seeded)
    assert [response.status_code for response in working.values()] == [200, 200, 200, 200]

    company.status = "expired"
    await db.commit()
    for fake in reached.values():
        fake.reset_mock()
    for response in (await _requests(db, seeded)).values():
        assert response.status_code == 404
        assert response.json()["error"]["details"] == UNAVAILABLE
    for fake in reached.values():
        fake.assert_not_awaited()
