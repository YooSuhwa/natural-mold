"""Tool connection card, step 1-6: in-run ``auth_required`` items name the exact resource.

* 1-A11: two MCP servers share a name and only one lacks the user's binding. The guard
  asks for that one only, by its server id, and the AG-UI payload's ``connection`` item
  carries that id (before the call: binding gone; after the call: the server's 401).
* 1-A12: an in-run ``insufficient_scope`` keeps the old item fields and adds the widened
  scope to ``connect.scope`` and to the requirement format.
* 1-A13: a plain 403 from an MCP tool stays a tool rejection the model reads, never a card.

The MCP tools come from the real loader (``_build_mcp_tools``) over the real SDK client;
only the HTTP transport is a mock. The guard is installed by ``with_connection_guard``
(card flag on, no access plan), reads credential and binding states from the test
database, and its interrupt goes through ``interrupt_fields`` (AG-UI conversion).
"""

from __future__ import annotations

import uuid
from typing import Any

import httpx
import pytest
from langchain_core.messages import AIMessage, BaseMessage, ToolMessage
from langchain_core.tools import BaseTool
from sqlalchemy.ext.asyncio import AsyncSession

from app.agent_runtime import mcp_auth_context, mcp_cache, mcp_tool_loader
from app.agent_runtime.ag_ui_v1_interrupt_payload import interrupt_fields
from app.agent_runtime.runtime import connection_guard_policy as policy_module
from app.agent_runtime.runtime.connection_guard import (
    ConnectionGuardMiddleware,
    with_connection_guard,
)
from app.config import settings
from app.models.mcp_server import McpServer
from app.models.mcp_tool import AgentMcpToolLink, McpTool
from app.models.resource_credential_binding import ResourceCredentialBinding
from app.tools.keys import ref_of
from tests.authz.e01_support import add_agent, add_credential, seed
from tests.authz.f07_support import interrupts, run_graph, tool_messages
from tests.authz.f12_mock_mcp import MockMcpServer, status
from tests.authz.unit_scope_fixture import TEST_ORG_ID, TEST_TENANT_ID
from tests.conftest import TEST_USER_ID, TestSession

pytestmark = pytest.mark.filterwarnings("ignore::DeprecationWarning")

SERVER_A, SERVER_B = "aaaaaaaa-0000-0000-0000-00000000000a", "bbbbbbbb-0000-0000-0000-00000000000b"
HOSTS = {SERVER_A: "mcp-a.example.test", SERVER_B: "mcp-b.example.test"}
SCOPE = 'Bearer error="insufficient_scope", scope="write"'
DONE = AIMessage(content="done")


@pytest.fixture(autouse=True)
def _card_on(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(settings, "tool_connection_card_enabled", True)
    monkeypatch.setattr(policy_module, "async_session", TestSession)
    mcp_auth_context._BUDGETS.clear()


def _route(monkeypatch: pytest.MonkeyPatch, servers: dict[str, MockMcpServer]) -> None:
    """Send each server id's host to its mock server (the SDK's guarded client)."""

    by_host = {HOSTS[server_id]: server for server_id, server in servers.items()}

    def handle(request: httpx.Request) -> httpx.Response:
        return by_host[request.url.host].handle(request)

    def client(**options: Any) -> httpx.AsyncClient:
        return httpx.AsyncClient(
            transport=httpx.MockTransport(handle),
            timeout=options.get("timeout") or httpx.Timeout(5.0),
        )

    monkeypatch.setattr("app.mcp.sdk.outbound_http_client", client)


def _config(server_id: str, credential_id: object, **overrides: Any) -> dict[str, Any]:
    """An MCP tool config as ``build_tools_config`` writes it (per-user, named "Slack")."""

    host = HOSTS[server_id]
    bound = credential_id is not None
    config: dict[str, Any] = {
        "definition_key": "mcp",
        "name": "post_message",
        "mcp_server_url": f"https://{host}/mcp",
        "mcp_server_id": server_id,
        "mcp_server_name": "Slack",
        "mcp_tool_name": "post_message",
        "mcp_transport_headers": {"Authorization": "Bearer user-a"} if bound else {},
        "credential_id": str(credential_id) if bound else None,
        "credential_mode": "per_user",
        "credential_fixable_by": "me",
        "credentials": {"access_token": "user-a", "scope": "read"} if bound else {},
        "credential_destination": {"allowed_hosts": [host], "empty_ok": not bound},
        "conversation_id": str(uuid.uuid4()),
        "tenant_id": str(TEST_TENANT_ID),
        "org_id": str(TEST_ORG_ID),
        "credential_subject_user_id": str(TEST_USER_ID),
        "user_id": str(TEST_USER_ID),
    }
    config.update(overrides)
    return config


class _Cfg:
    """The runtime config fields the guard reads (no access plan: card flag installs it)."""

    def __init__(self, configs: list[dict[str, Any]]) -> None:
        self.tools_config = configs
        self.access_plan = None
        self.caller_user_id = str(TEST_USER_ID)
        self.agent_owner_user_id = None
        self.user_id = str(TEST_USER_ID)
        self.room_execution = None


async def _graph(configs: list[dict[str, Any]], responses_for: Any) -> tuple[Any, dict]:
    from app.models.resource_policy import ResourcePolicy
    from app.tools.tiers import mcp_tier

    async with TestSession() as db:
        agent = await add_agent(db)
        for config in configs:
            server = McpServer(
                id=uuid.UUID(config["mcp_server_id"]),
                tenant_id=TEST_TENANT_ID,
                org_id=TEST_ORG_ID,
                user_id=TEST_USER_ID,
                name=config["mcp_server_name"],
                credential_mode=config["credential_mode"],
                transport="streamable_http",
                url=config["mcp_server_url"],
            )
            schema = {"type": "object", "properties": {"text": {"type": "string"}}}
            row = McpTool(
                id=uuid.uuid4(),
                server_id=server.id,
                name=config["mcp_tool_name"],
                input_schema=schema,
            )
            db.add_all([server, row])
            await db.flush()
            db.add(AgentMcpToolLink(agent_id=agent.id, mcp_tool_id=row.id))
            tier = mcp_tier(row, server)
            db.add(
                ResourcePolicy(
                    tenant_id=TEST_TENANT_ID,
                    resource_key=f"mcp:{row.id}",
                    allowed_modes=["never"],
                    preapprove_tier3=tier.effective_tier == 3,
                    preapproved_fingerprint=tier.tool_fingerprint
                    if tier.effective_tier == 3
                    else None,
                )
            )
            config.update(
                agent_id=str(agent.id),
                mcp_tool_id=str(row.id),
                mcp_approved_definition={"input_schema": schema},
            )
        await db.commit()
    await mcp_cache.clear_mcp_tool_cache()
    tools: list[BaseTool] = await mcp_tool_loader._build_mcp_tools(configs)
    by_key = {ref_of(tool).key: tool.name for tool in tools}
    by_server = {cfg["mcp_server_id"]: by_key[f"mcp:{cfg['mcp_tool_id']}"] for cfg in configs}
    middleware = with_connection_guard([], _Cfg(configs), tools, mode="interrupt")
    assert isinstance(middleware[-1], ConnectionGuardMiddleware)
    responses: list[BaseMessage] = [*responses_for(by_server), DONE]
    return run_graph(responses, tools, middleware), by_server  # type: ignore[arg-type]


def _calls(*names: str) -> AIMessage:
    return AIMessage(
        content="",
        tool_calls=[
            {"id": f"call-{i}", "name": n, "args": {"text": "hi"}, "type": "tool_call"}
            for i, n in enumerate(names)
        ],
    )


def _calls_both(by_server: dict[str, str]) -> list[BaseMessage]:
    return [_calls(by_server[SERVER_A], by_server[SERVER_B])]


async def _bind(db: AsyncSession, credential_id: uuid.UUID, server_id: str) -> None:
    db.add(
        ResourceCredentialBinding(
            org_id=TEST_ORG_ID,
            tenant_id=TEST_TENANT_ID,
            user_id=TEST_USER_ID,
            resource_type="mcp_server",
            resource_id=uuid.UUID(server_id),
            credential_id=credential_id,
        )
    )
    await db.commit()


async def _per_user_credential(db: AsyncSession, *bound_to: str) -> uuid.UUID:
    await seed(db)
    credential = await add_credential(db, definition_key="mcp_oauth2")
    for server_id in bound_to:
        await _bind(db, credential.id, server_id)
    return credential.id


def _card(payload: dict[str, Any]) -> dict[str, Any]:
    fields = interrupt_fields(payload)
    assert fields["reason"] == "moldy.auth_required"
    return fields["metadata"]["moldy"]


async def _only_b_is_asked(
    db: AsyncSession, monkeypatch: pytest.MonkeyPatch, *, one_credential: bool
) -> None:
    """Server A has the user's binding, server B (same name "Slack") has none."""

    credential_a = await _per_user_credential(db, SERVER_A)
    credential_b = credential_a if one_credential else await _per_user_credential(db)
    servers = {SERVER_A: MockMcpServer(), SERVER_B: MockMcpServer()}
    _route(monkeypatch, servers)
    configs = [_config(SERVER_A, credential_a), _config(SERVER_B, credential_b)]
    run, by_server = await _graph(configs, _calls_both)
    assert by_server[SERVER_A] != by_server[SERVER_B]

    (payload,) = interrupts(await run.start())

    assert [s.calls("tools/call") for s in servers.values()] == [0, 0]
    (item,) = payload["items"]
    assert item["resource_id"] == SERVER_B
    assert item["resource_name"] == "Slack"
    assert item["tool_names"] == [by_server[SERVER_B]]
    assert item["credential_id"] == str(credential_b)
    assert item["connect"] == {"kind": "binding"}
    (public,) = _card(payload)["items"]
    assert public["resource_name"] == "Slack"
    assert public["tool_names"] == [by_server[SERVER_B]]
    assert public["connection"]["resource"]["id"] == SERVER_B
    assert public["connection"]["resource"]["type"] == "mcp_server"
    assert public["connection"]["connect"]["kind"] == "binding"
    assert public["connection"]["fixable_by"] == "me"


@pytest.mark.asyncio
async def test_a11_before_the_call_only_the_unbound_same_name_server_is_asked(
    db: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    await _only_b_is_asked(db, monkeypatch, one_credential=False)


@pytest.mark.asyncio
async def test_a11_one_credential_bound_to_only_one_of_two_same_name_servers(
    db: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    await _only_b_is_asked(db, monkeypatch, one_credential=True)


@pytest.mark.asyncio
async def test_a11_two_unbound_servers_with_one_name_stay_two_items(
    db: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    credential_id = await _per_user_credential(db)
    _route(monkeypatch, {SERVER_A: MockMcpServer(), SERVER_B: MockMcpServer()})
    configs = [_config(SERVER_A, credential_id), _config(SERVER_B, credential_id)]
    run, by_server = await _graph(configs, _calls_both)

    (payload,) = interrupts(await run.start())

    by_id = {item["resource_id"]: item for item in payload["items"]}
    assert set(by_id) == {SERVER_A, SERVER_B}
    for server_id, item in by_id.items():
        assert item["tool_names"] == [by_server[server_id]]
    public = {i["connection"]["resource"]["id"]: i for i in _card(payload)["items"]}
    assert set(public) == {SERVER_A, SERVER_B}
    assert public[SERVER_B]["tool_names"] == [by_server[SERVER_B]]


@pytest.mark.asyncio
async def test_a11_after_the_call_the_unbound_servers_401_names_its_id(
    db: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    credential_id = await _per_user_credential(db, SERVER_A)
    servers = {SERVER_A: MockMcpServer(), SERVER_B: MockMcpServer(call=status(401))}
    _route(monkeypatch, servers)
    configs = [_config(SERVER_A, credential_id), _config(SERVER_B, None)]
    run, by_server = await _graph(configs, _calls_both)

    (payload,) = interrupts(await run.start())

    assert [s.calls("tools/call") for s in servers.values()] == [1, 1]
    (item,) = payload["items"]
    assert (item["resource_id"], item["resource_name"]) == (SERVER_B, "Slack")
    assert item["tool_names"] == [by_server[SERVER_B]]
    assert item["credential_id"] is None and item["connect"] == {"kind": "binding"}
    (public,) = _card(payload)["items"]
    assert public["connection"]["resource"]["id"] == SERVER_B
    assert public["connection"]["connect"]["kind"] == "binding"
    assert public["connection"]["tool_names"] == [by_server[SERVER_B]]


@pytest.mark.asyncio
async def test_a12_in_run_scope_step_up_keeps_old_fields_and_adds_the_widened_scope(
    db: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    credential_id = await _per_user_credential(db, SERVER_A)
    server = MockMcpServer(call=status(403, SCOPE))
    _route(monkeypatch, {SERVER_A: server})
    run, by_server = await _graph(
        [_config(SERVER_A, credential_id)], lambda names: [_calls(names[SERVER_A])]
    )

    (payload,) = interrupts(await run.start())

    assert server.calls("tools/call") == 1
    assert payload["reason"] == "scope_upgrade"
    (item,) = payload["items"]
    assert item["resource_id"] == SERVER_A
    assert item["connect"] == {"kind": "oauth", "scope": "read write"}
    card = _card(payload)
    assert card["reason"] == "scope_upgrade"
    (public,) = card["items"]
    assert public["resource_name"] == "Slack"
    assert public["resource_type"] == "mcp_server"
    assert public["fixable_by"] == "me"
    assert public["credential_id"] == str(credential_id)
    assert public["connect"] == {"kind": "oauth", "scope": "read write"}
    connection = public["connection"]
    assert connection["reason"] == "scope_upgrade"
    assert connection["connect"]["kind"] == "oauth"
    assert connection["connect"]["scope"] == "read write"
    assert connection["resource"]["id"] == SERVER_A
    assert by_server[SERVER_A] in connection["tool_names"]


@pytest.mark.asyncio
async def test_a13_a_plain_403_is_a_tool_rejection_not_a_connection_card(
    db: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    credential_id = await _per_user_credential(db, SERVER_A)
    server = MockMcpServer(call=status(403))
    _route(monkeypatch, {SERVER_A: server})
    run, by_server = await _graph(
        [_config(SERVER_A, credential_id)], lambda names: [_calls(names[SERVER_A])]
    )

    result = await run.start()

    assert not interrupts(result)
    assert server.calls("tools/call") == 1
    rejection = tool_messages(result)["call-0"]
    assert isinstance(rejection, ToolMessage) and rejection.status == "error"
    assert str(rejection.content).startswith(
        f"[MCP Auth Error] {by_server[SERVER_A]}: permission_denied (HTTP 403)"
    )
    auth = rejection.artifact["mcp_auth_error"]
    assert auth["kind"] == "permission_denied" and auth["interrupt"] is None
    assert "connection_guard" not in rejection.artifact
    assert result["messages"][-1].content == "done"
