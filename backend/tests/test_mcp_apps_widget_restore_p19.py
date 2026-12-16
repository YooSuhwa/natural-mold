"""MCP Apps, stage 5 (5-A3): a stored widget stopped by a connection its viewer makes
themselves still opens after a reload and its result asks for that connection, so the host
shows its card; the replay never loads a column lazily; and the requirement says what the
private chat card says for the same state."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy import delete
from sqlalchemy.ext.asyncio import AsyncSession

from app.authz.company_catalog import CREDENTIAL_ORGS_KEY, with_designation
from app.config import settings
from app.mcp.apps_binding_connection import credential_for_context
from app.mcp.apps_binding_store import McpAppsError, authorize_binding
from app.models.agent import Agent
from app.models.conversation_run import utc_now_naive
from app.models.credential import Credential
from app.models.mcp_server import McpServer
from app.models.mcp_tool import McpTool
from app.models.organization import Tenant
from app.models.resource_credential_binding import ResourceCredentialBinding
from tests.authz.e07_support import credential as company_credential
from tests.authz.f05_support import bind, secret
from tests.conftest import TEST_USER_ID
from tests.legacy_chat_fixture import opt_out_of_chat_gate
from tests.test_ag_ui_widget_access import widget as widget
from tests.test_ag_ui_widget_read_recovery import connection as connection
from tests.test_mcp_apps_router import _app_for_session
from tests.test_mcp_apps_service import _seed as seed_mcp_app

if TYPE_CHECKING:
    from tests.authz.private_scope_fixture import PrivateScopes
    from tests.test_ag_ui_widget_access import Widget

pytest_plugins = ["tests.authz.private_scope_fixture", "tests.authz.private_mcp_apps_fixture"]


def _card(monkeypatch: pytest.MonkeyPatch, enabled: bool) -> None:
    monkeypatch.setattr(settings, "tool_connection_card_enabled", enabled)


def _pointer(widget: Widget) -> frozenset[tuple[str, str]]:
    return frozenset({(widget.original.tool_call_id, str(widget.minted))})


async def _restore(client: AsyncClient, widget: Widget) -> tuple[int, dict[str, Any]]:
    """The host's widget result request (GET) after the pointer was read."""
    url = (
        f"/api/conversations/{widget.conversation.id}/runs/{widget.run.id}"
        f"/mcp-apps/{widget.original.tool_call_id}"
    )
    response = await client.get(url, params={"binding_id": str(widget.minted)})
    return response.status_code, response.json()


async def _bound_credential(db: AsyncSession, row: ResourceCredentialBinding) -> Credential:
    credential = await db.get(Credential, row.credential_id)
    assert credential is not None
    return credential


async def _break(
    db: AsyncSession, widget: Widget, row: ResourceCredentialBinding, change: str
) -> Credential:
    """Leave the widget's connection in a state only its viewer's own connecting fixes."""
    server = await db.get(McpServer, widget.original.mcp_server_id)
    assert server is not None
    credential = await _bound_credential(db, row)
    if change == "no_binding":
        await db.execute(
            delete(ResourceCredentialBinding).where(ResourceCredentialBinding.id == row.id)
        )
    elif change == "own_unusable":
        credential.status = "expired"
    elif change == "bound_for_another_definition":
        server.credential_definition_key = "mcp_secret"
    elif change == "shared_own_unusable":
        server.credential_mode, server.credential_id = "shared", credential.id
        credential.status = "disabled"
    await db.commit()
    return credential


async def test_a_replayed_widget_names_its_missing_connection_without_lazy_loading(
    db: AsyncSession,
    widget: Widget,
    connection: ResourceCredentialBinding,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The replay loads only the columns it reads; the refusal names the server and tool."""
    _card(monkeypatch, True)
    await _break(db, widget, connection, "no_binding")
    db.expunge_all()
    replayed = await authorize_binding(
        db,
        conversation_id=widget.conversation.id,
        run_id=widget.run.id,
        tool_call_id=widget.original.tool_call_id,
        context=widget.context,
        binding_id=widget.minted,
        for_replay=True,
    )
    with pytest.raises(McpAppsError) as refused:
        await credential_for_context(db, replayed)

    [req] = refused.value.connection
    assert (req["reason"], req["connect"]["kind"], req["fixable_by"]) == (
        "missing",
        "binding",
        "me",
    )
    assert req["resource"]["name"] == "Private MCP App"
    assert req["tool_names"] == [widget.original.remote_tool_name]


async def test_reloading_a_conversation_whose_widget_lost_its_connection_still_reads_it(
    raw_client: AsyncClient,
    widget: Widget,
    connection: ResourceCredentialBinding,
    db: AsyncSession,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The journal read keeps the widget's pointer, and the host's result request then
    answers with the connection to make for its card."""
    await db.execute(opt_out_of_chat_gate(widget.context.tenant_id))
    _card(monkeypatch, True)
    await _break(db, widget, connection, "no_binding")

    url = f"/api/conversations/{widget.conversation.id}/ag-ui/events"
    read = await raw_client.get(url, params={"runId": str(widget.run.id)})
    assert read.status_code == 200, read.text
    (card,) = [
        frame
        for frame in read.json()["frames"]
        if frame["event"].get("activityType") == "moldy.mcp_app"
    ]
    assert card["event"]["content"]["binding_id"] == str(widget.minted)

    status, body = await _restore(raw_client, widget)
    assert status == 409
    [req] = body["error"]["details"]["connection"]["requirements"]
    assert (req["reason"], req["connect"]["kind"], req["fixable_by"]) == (
        "missing",
        "binding",
        "me",
    )


@pytest.mark.parametrize(
    ("change", "status", "reason", "kind"),
    [
        ("no_binding", 409, "missing", "binding"),
        ("own_unusable", 409, "expired", "api_key"),
        ("bound_for_another_definition", 409, "missing", "binding"),
        ("shared_own_unusable", 403, "expired", "api_key"),
    ],
)
async def test_a_widget_waiting_for_its_viewers_own_connection_stays_and_asks_for_it(
    raw_client: AsyncClient,
    widget: Widget,
    connection: ResourceCredentialBinding,
    db: AsyncSession,
    private_scopes: PrivateScopes,
    monkeypatch: pytest.MonkeyPatch,
    change: str,
    status: int,
    reason: str,
    kind: str,
) -> None:
    _card(monkeypatch, True)
    credential = await _break(db, widget, connection, change)

    assert await widget.read(db) == _pointer(widget)
    assert not await widget.read(db, private_scopes.second)
    got, body = await _restore(raw_client, widget)
    assert got == status
    [req] = body["error"]["details"]["connection"]["requirements"]
    assert (req["reason"], req["connect"]["kind"], req["fixable_by"]) == (reason, kind, "me")
    assert (req["phase"], req["tool_names"]) == ("in_run", [widget.original.remote_tool_name])
    assert "subject_user_id" not in req
    own = str(credential.id) if reason == "expired" else None
    assert req["connect"]["credential_id"] == own


async def _company_key(db: AsyncSession, widget: Widget) -> tuple[Credential, Tenant]:
    ctx = widget.context
    company = await company_credential(db, tenant_id=ctx.tenant_id)
    tenant = await db.get(Tenant, ctx.tenant_id)
    server = await db.get(McpServer, widget.original.mcp_server_id)
    assert tenant is not None and server is not None
    tenant.settings = with_designation(
        tenant.settings, CREDENTIAL_ORGS_KEY, company.id, [ctx.org_id]
    )
    server.credential_mode, server.credential_id = "shared", company.id
    await db.commit()
    return company, tenant


@pytest.mark.parametrize(
    "change",
    [
        "company_key_unusable",
        "company_key_not_designated",
        "tool_disabled",
        "tool_not_approved",
        "agent_archived",
    ],
)
async def test_a_widget_the_viewer_cannot_fix_by_connecting_stays_hidden(
    widget: Widget,
    connection: ResourceCredentialBinding,
    db: AsyncSession,
    monkeypatch: pytest.MonkeyPatch,
    change: str,
) -> None:
    """A company key the viewer cannot repair, and every other refusal, even with the
    viewer's own connection also missing, keep the widget hidden as before."""
    _card(monkeypatch, True)
    if change.startswith("company_key"):
        company, tenant = await _company_key(db, widget)
        assert await widget.read(db) == _pointer(widget)
        if change == "company_key_unusable":
            company.status = "expired"
        else:
            tenant.settings = with_designation(tenant.settings, CREDENTIAL_ORGS_KEY, company.id, [])
        await db.commit()
    else:
        await _break(db, widget, connection, "no_binding")
        assert await widget.read(db) == _pointer(widget)
        tool = await db.get(McpTool, widget.original.mcp_tool_id)
        agent = await db.get(Agent, widget.run.agent_id)
        assert tool is not None and agent is not None
        if change == "tool_disabled":
            tool.enabled = False
        elif change == "tool_not_approved":
            tool.review_state = "pending"
        else:
            agent.archived_at, agent.archived_by = utc_now_naive(), widget.context.user_id
        await db.commit()
    assert not await widget.read(db)


@pytest.mark.parametrize("change", ["no_binding", "own_unusable", "shared_own_unusable"])
async def test_with_the_card_flag_off_a_widget_without_its_connection_stays_hidden(
    widget: Widget,
    connection: ResourceCredentialBinding,
    db: AsyncSession,
    monkeypatch: pytest.MonkeyPatch,
    change: str,
) -> None:
    _card(monkeypatch, False)
    assert await widget.read(db) == _pointer(widget)
    await _break(db, widget, connection, change)
    assert not await widget.read(db)


@pytest.mark.parametrize("status", ["expired", "disabled"])
async def test_an_own_per_user_credential_that_is_not_usable_asks_to_reconnect_it(
    db: AsyncSession, monkeypatch: pytest.MonkeyPatch, status: str
) -> None:
    """The private chat card asks to reconnect the account's own unusable credential
    (``expired``), not to bind one; the widget result and the host's resource read agree."""
    _card(monkeypatch, True)
    seeded = await seed_mcp_app(db)
    server = await db.get(McpServer, seeded.server.id)
    assert server is not None
    server.credential_mode, server.credential_definition_key = "per_user", "http_bearer"
    own = await secret(db, TEST_USER_ID, "own-per-user-token")
    await bind(db, TEST_USER_ID, "mcp_server", server.id, own)
    own.status = status
    await db.commit()

    url = f"/api/conversations/{seeded.conversation.id}/runs/{seeded.run.id}/mcp-apps/tool-call-1"
    body = {"method": "mcp-apps/read-resource", "params": {"uri": "ui://weather/dashboard"}}
    app = _app_for_session(db, bypass_csrf=True)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        restored = await client.get(url, params={"binding_id": str(seeded.binding_id)})
        read = await client.post(url, json=body)

    for response in (restored, read):
        assert response.status_code == 409
        error = response.json()["error"]
        assert error["code"] == "credential_binding_required"
        [req] = error["details"]["connection"]["requirements"]
        assert (req["reason"], req["connect"]["kind"], req["fixable_by"]) == (
            "expired",
            "api_key",
            "me",
        )
        assert req["connect"]["credential_id"] == str(own.id)
        assert req["connect"]["definition_key"] == "http_bearer"
        assert (req["resource"]["name"], req["tool_names"]) == ("Weather", ["weather"])
