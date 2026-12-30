"""Tool connection card, stage 5, other surfaces: MCP Apps and the direct tool test give the
host the caller's public connection requirements for a card that does not continue (5-A3),
and the external Agent API answers with ``details.connection`` without opening a wait."""

from __future__ import annotations

import time
import uuid
from datetime import datetime
from typing import Any
from unittest.mock import AsyncMock, patch

import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.agent_api import runtime_service
from app.config import settings
from app.credentials import tenant_encryption
from app.credentials.registry import registry
from app.mcp.auth import ResolvedMcpAuth
from app.models.agent_api import AgentDeployment
from app.models.conversation import Conversation
from app.models.conversation_run import ConversationRun, utc_now_naive
from app.models.conversation_run_input import ConversationRunInput
from app.models.credential import Credential
from app.models.mcp_server import McpServer
from app.models.mcp_tool import AgentMcpToolLink
from app.models.tool import AgentToolLink
from app.models.tool_connection_wait import ToolConnectionWait
from app.tools.execution_scope import ToolRunOptions, ToolRunTarget
from app.tools.registry import registry as tool_registry
from app.tools.runner import run_tool
from tests.authz.d04_support import add_server
from tests.authz.e01_support import add_credential
from tests.authz.f05_support import CALLER, bind, per_user_tool, secret
from tests.authz.unit_scope_fixture import TEST_ORG_ID, TEST_TENANT_ID, unit_context
from tests.conftest import TEST_USER_ID, TestSession
from tests.integration._seed import seed_conversation_with_agent
from tests.test_mcp_apps_router import _app_for_session
from tests.test_mcp_apps_service import _seed as seed_mcp_app

MESSAGES = [{"role": "user", "content": "Hi"}]


def _card(monkeypatch: pytest.MonkeyPatch, enabled: bool) -> None:
    monkeypatch.setattr(settings, "tool_connection_card_enabled", enabled)


async def _widget_errors(db: AsyncSession, server_change: str) -> list[dict[str, Any]]:
    """The widget restore (GET) and the iframe host's resource read (POST) of one app."""
    seeded = await seed_mcp_app(db)
    server = await db.get(McpServer, seeded.server.id)
    assert server is not None
    if server_change == "per_user":
        server.credential_mode, server.credential_definition_key = "per_user", "http_bearer"
    else:
        credential = await secret(db, TEST_USER_ID, "expired-token")
        credential.status = "expired"
        server.credential_id = credential.id
    await db.commit()
    url = f"/api/conversations/{seeded.conversation.id}/runs/{seeded.run.id}/mcp-apps/tool-call-1"
    app = _app_for_session(db, bypass_csrf=True)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        responses = [await client.get(url, params={"binding_id": str(seeded.binding_id)})]
        if server_change == "per_user":
            body = {"method": "mcp-apps/read-resource", "params": {"uri": "ui://weather/dashboard"}}
            responses.append(await client.post(url, json=body))
    return [{"status": r.status_code, **r.json()["error"]} for r in responses]


@pytest.mark.parametrize(
    ("change", "status", "reason", "kind"),
    [("per_user", 409, "missing", "binding"), ("expired", 403, "expired", "api_key")],
)
async def test_an_mcp_app_stopped_by_the_connection_tells_the_host_what_to_connect(
    db: AsyncSession,
    monkeypatch: pytest.MonkeyPatch,
    change: str,
    status: int,
    reason: str,
    kind: str,
) -> None:
    _card(monkeypatch, True)
    errors = await _widget_errors(db, change)

    restored, *read = errors
    assert restored["status"] == status
    [req] = restored["details"]["connection"]["requirements"]
    assert (req["reason"], req["connect"]["kind"], req["fixable_by"]) == (reason, kind, "me")
    assert (req["phase"], req["tool_names"]) == ("in_run", ["weather"])
    assert req["resource"]["name"] == "Weather"
    assert "subject_user_id" not in req
    for host in read:
        assert host["status"] == status
        assert host["details"]["connection"] == restored["details"]["connection"]


@pytest.mark.parametrize("change", ["per_user", "expired"])
async def test_with_the_card_flag_off_mcp_app_errors_are_as_before(
    db: AsyncSession, monkeypatch: pytest.MonkeyPatch, change: str
) -> None:
    _card(monkeypatch, False)
    for error in await _widget_errors(db, change):
        assert set(error["details"]) == {"code", "message"}


@pytest.mark.parametrize(
    ("status", "reason", "kind"),
    [("auth_needed", "expired", "api_key"), ("transient", "transient", "none")],
)
async def test_an_mcp_app_whose_token_refresh_fails_tells_the_host_what_to_do(
    db: AsyncSession, monkeypatch: pytest.MonkeyPatch, status: str, reason: str, kind: str
) -> None:
    _card(monkeypatch, True)
    seeded = await seed_mcp_app(db)
    server = await db.get(McpServer, seeded.server.id)
    assert server is not None
    server.credential_id = (await secret(db, TEST_USER_ID, "refreshing-token")).id
    await db.commit()

    async def refused(*_args: Any, **_kwargs: Any) -> ResolvedMcpAuth:
        return ResolvedMcpAuth(credentials=None, headers={}, error="refresh failed", status=status)

    monkeypatch.setattr("app.services.mcp_apps_service.resolve_mcp_auth", refused)
    url = f"/api/conversations/{seeded.conversation.id}/runs/{seeded.run.id}/mcp-apps/tool-call-1"
    body = {"method": "mcp-apps/read-resource", "params": {"uri": "ui://weather/dashboard"}}
    app = _app_for_session(db, bypass_csrf=True)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        response = await client.post(url, json=body)

    assert response.status_code == 403
    [req] = response.json()["error"]["details"]["connection"]["requirements"]
    assert (req["reason"], req["connect"]["kind"], req["fixable_by"]) == (reason, kind, "me")
    assert (req["phase"], req["tool_names"], req["resource"]["name"]) == (
        "in_run",
        ["weather"],
        "Weather",
    )


async def test_with_the_flags_off_an_mcp_app_call_does_not_turn_a_disabled_connection_on(
    db: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Without the card flag the frame call does not check the status first; the expired
    token's refresh must still leave the user's ``disabled`` alone (main refreshed it back to
    ``active`` and used it)."""
    _card(monkeypatch, False)
    seeded = await seed_mcp_app(db)
    server = await db.get(McpServer, seeded.server.id)
    assert server is not None
    credential = await add_credential(db, owner=TEST_USER_ID, definition_key="mcp_oauth2")
    await tenant_encryption.seal(
        credential,
        {
            "access_token": "old",
            "refresh_token": "refresh-1",
            "expires_at": time.time() - 100,
            "access_token_url": "https://issuer.example/token",
            "client_id": "cid",
            "authentication": "none",
        },
        db=db,
    )
    credential.status = "disabled"
    server.credential_id = credential.id
    await db.commit()
    calls: list[str] = []

    async def refresh(values: dict[str, Any]) -> dict[str, Any]:
        calls.append(str(values.get("refresh_token")))
        return {"access_token": "fresh", "expires_at": time.time() + 3600}

    monkeypatch.setattr(registry.require("mcp_oauth2"), "pre_authentication", refresh)
    read = AsyncMock(return_value={"success": False})
    monkeypatch.setattr("app.services.mcp_apps_service.read_mcp_resource_once", read)
    url = f"/api/conversations/{seeded.conversation.id}/runs/{seeded.run.id}/mcp-apps/tool-call-1"
    body = {"method": "mcp-apps/read-resource", "params": {"uri": "ui://weather/dashboard"}}
    app = _app_for_session(db, bypass_csrf=True)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        response = await client.post(url, json=body)

    assert response.status_code == 403
    assert calls == [] and read.await_count == 0
    async with TestSession() as fresh:
        stored = await fresh.get(Credential, credential.id)
        assert stored is not None and stored.status == "disabled"


async def _tool_run(db: AsyncSession) -> Any:
    from tests.authz.d04_support import add_tool

    tool = await add_tool(db, owner=CALLER)
    tool.credential_mode, tool.credential_definition_key = "per_user", "http_bearer"
    tool.parameters = {"url": "https://api.example.test"}
    await db.commit()
    result = await run_tool(
        db, ToolRunTarget(tool.id, unit_context(CALLER)), ToolRunOptions(registry=tool_registry)
    )
    return tool, result


async def test_a_direct_tool_test_without_the_callers_connection_returns_the_requirement(
    db: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    from tests.authz.e01_support import seed

    await seed(db)
    _card(monkeypatch, True)
    tool, result = await _tool_run(db)

    out = result.to_dict()
    assert out["success"] is False
    assert (out["error"] or "").startswith("credential_binding_required")
    [req] = out["connection"]["requirements"]
    assert (req["reason"], req["connect"]["kind"], req["fixable_by"]) == (
        "missing",
        "binding",
        "me",
    )
    assert req["resource"] == {"type": "tool", "id": str(tool.id), "name": tool.name}
    assert "subject_user_id" not in req


async def test_with_the_card_flag_off_a_direct_tool_test_result_is_as_before(
    db: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    from tests.authz.e01_support import seed

    await seed(db)
    _card(monkeypatch, False)
    _, result = await _tool_run(db)

    assert set(result.to_dict()) == {"success", "result", "error", "http_status", "duration_ms"}


async def test_the_agent_api_answers_a_missing_required_connection_without_a_wait(
    client: AsyncClient, db: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    from tests.test_agent_runtime_public_api import _seed_deployed_agent_with_key

    _card(monkeypatch, True)
    monkeypatch.setattr(settings, "tool_connection_wait_enabled", True)
    monkeypatch.setattr(settings, "prepared_run_lease_enabled", False)
    agent, deployment, _key, cleartext = await _seed_deployed_agent_with_key(db)
    tool = await per_user_tool(db, agent, owner=TEST_USER_ID)
    link = await db.scalar(select(AgentToolLink).where(AgentToolLink.tool_id == tool.id))
    assert link is not None
    link.required = True
    await db.commit()

    async def never(*_a: Any, **_k: Any) -> str:
        raise AssertionError("the run must not start")

    monkeypatch.setattr(runtime_service, "execute_agent_invoke", never)
    public_id = await db.scalar(
        select(AgentDeployment.public_id).where(AgentDeployment.id == deployment.id)
    )
    response = await client.post(
        "/v1/runs/wait",
        headers={"Authorization": f"Bearer {cleartext}"},
        json={"agent_id": public_id, "input": {"messages": MESSAGES}},
    )

    assert response.status_code == 409, response.text
    [req] = response.json()["error"]["details"]["connection"]["requirements"]
    assert (req["reason"], req["required"], req["fixable_by"]) == ("missing", True, "me")
    assert req["resource"] == {"type": "tool", "id": str(tool.id), "name": tool.name}
    assert (req["connect"]["kind"], req["connect"]["credential_id"]) == ("binding", None)
    assert "subject_user_id" not in req
    assert await db.scalar(select(func.count(ToolConnectionWait.id))) == 0


async def test_the_agent_api_answers_provider_trouble_with_503_and_no_wait(
    client: AsyncClient, db: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    from tests.authz.test_connection_skip_p3 import _expired_oauth, _provider, _status
    from tests.test_connection_skip_agent_api_p3 import _seed

    public_id, cleartext, _kept, _optional = await _seed(db, monkeypatch)
    monkeypatch.setattr(settings, "tool_connection_wait_enabled", True)
    deployment = await db.scalar(
        select(AgentDeployment).where(AgentDeployment.public_id == public_id)
    )
    assert deployment is not None
    server, mcp_tool = await add_server(db, owner=TEST_USER_ID)
    server.credential_mode, server.credential_definition_key = "per_user", "mcp_oauth2"
    db.add(AgentMcpToolLink(agent_id=deployment.agent_id, mcp_tool_id=mcp_tool.id, required=True))
    await db.commit()
    await bind(db, TEST_USER_ID, "mcp_server", server.id, await _expired_oauth(db, TEST_USER_ID))
    _provider(monkeypatch, _status(503))

    async def never(*_a: Any, **_k: Any) -> str:
        raise AssertionError("the run must not start")

    monkeypatch.setattr(runtime_service, "execute_agent_invoke", never)
    response = await client.post(
        "/v1/runs/wait",
        headers={"Authorization": f"Bearer {cleartext}"},
        json={"agent_id": public_id, "input": {"messages": MESSAGES}},
    )

    assert response.status_code == 503, response.text
    assert response.json()["error"]["code"] == "CREDENTIAL_TEMPORARILY_UNAVAILABLE"
    [req] = response.json()["error"]["details"]["connection"]["requirements"]
    assert req["reason"] == "transient"
    assert await db.scalar(select(func.count(ToolConnectionWait.id))) == 0


SLACK_CREDENTIAL = "cred-slack-private"


async def _public_record(client: AsyncClient, token: str) -> tuple[dict[str, Any], str]:
    with patch(
        "app.routers.shares.chat_service.list_messages_from_checkpointer",
        new=AsyncMock(return_value=[]),
    ):
        response = await client.get(f"/api/shares/{token}")
    assert response.status_code == 200, response.text
    return response.json(), response.text


async def _add_run(conversation_id: uuid.UUID, at: datetime, status: str, **metadata: Any) -> None:
    async with TestSession() as db:
        db.add(
            ConversationRun(
                conversation_id=conversation_id,
                org_id=TEST_ORG_ID,
                tenant_id=TEST_TENANT_ID,
                user_id=TEST_USER_ID,
                status=status,
                source="chat",
                created_at=at,
                metadata_json=metadata or None,
            )
        )
        await db.commit()


async def _hold_input(conversation_id: uuid.UUID) -> uuid.UUID:
    async with TestSession() as db:
        conversation = await db.get_one(Conversation, conversation_id)
        held = ConversationRunInput(
            conversation_id=conversation_id,
            agent_id=conversation.agent_id,
            user_id=TEST_USER_ID,
            position=1,
            client_request_id=uuid.uuid4().hex,
            source="chat",
            status="pending",
            input_payload={},
        )
        db.add(held)
        await db.flush()
        wait = ToolConnectionWait(
            tenant_id=TEST_TENANT_ID,
            org_id=TEST_ORG_ID,
            conversation_id=conversation_id,
            agent_id=conversation.agent_id,
            user_id=TEST_USER_ID,
            target_kind="input",
            input_id=held.id,
            status="waiting",
            requirements=[_slack_requirement()],
        )
        db.add(wait)
        await db.commit()
        return wait.id


def _slack_requirement() -> dict[str, Any]:
    return {
        "version": 1,
        "reason": "expired",
        "phase": "admission",
        "required": True,
        "resource": {"type": "mcp_server", "id": str(uuid.uuid4()), "name": "Slack"},
        "tool_names": ["slack_post"],
        "fixable_by": "me",
        "subject_user_id": str(TEST_USER_ID),
        "connect": {"kind": "oauth", "credential_id": SLACK_CREDENTIAL},
    }


@pytest.mark.usefixtures("share_saver")
@pytest.mark.parametrize("enabled", [True, False])
async def test_the_public_shared_record_reads_a_request_stopped_before_it_ran_per_request(
    client: AsyncClient, monkeypatch: pytest.MonkeyPatch, enabled: bool
) -> None:
    """The line ends the record where the private chat shows a card for a request that
    never ran (a launch failure kept with its connection, a held start), read for each
    request though the share cache keeps the snapshot of an unmoved checkpoint, with
    booleans only; a later run clears it; with the card off the record reads as before."""
    _card(monkeypatch, enabled)
    conversation_id = await seed_conversation_with_agent()
    created = await client.post(f"/api/conversations/{conversation_id}/share")
    token = created.json()["share_token"]
    start = utc_now_naive()

    async def republish() -> None:
        assert (await client.put(f"/api/conversations/{conversation_id}/share")).status_code == 200

    before, before_text = await _public_record(client, token)
    await _add_run(
        conversation_id, start, "failed", connection=[_slack_requirement()], checkpoint_id=None
    )
    assert (await _public_record(client, token))[1] == before_text
    await republish()
    failed, failed_text = await _public_record(client, token)
    await _add_run(conversation_id, utc_now_naive(), "completed")
    await republish()
    went_on, _ = await _public_record(client, token)
    wait_id = await _hold_input(conversation_id)
    await republish()
    held, held_text = await _public_record(client, token)
    async with TestSession() as db:
        wait = await db.get_one(ToolConnectionWait, wait_id)
        wait.status = "canceled"
        await db.commit()
    ended, _ = await _public_record(client, token)

    flags = [
        (view["connection_stop_notice"], view["connection_stopped"])
        for view in (before, failed, went_on, held, ended)
    ]
    if enabled:
        assert flags == [(True, False), (True, True), (True, False), (True, True), (True, False)]
    else:
        assert flags == [(False, False)] * 5
        shown = [{**view, "shared_at": None} for view in (before, failed, held)]
        assert shown[0] == shown[1] == shown[2]
    for text in (failed_text, held_text):
        assert "Slack" not in text
        assert SLACK_CREDENTIAL not in text
        assert str(wait_id) not in text
        assert str(TEST_USER_ID) not in text
