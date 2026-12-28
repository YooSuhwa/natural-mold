"""What people read when the gateway's relay refuses a server (mcp-runtime ``relay.py``, D10).

The relay is the runtime's own code in a thread, so a change in how it answers fails here.
Nothing leaves the machine: the relay refuses a private address before it dials, and the
tests that need a server behind it let it dial loopback.
"""

from __future__ import annotations

import importlib
import json
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

import pytest
from fastmcp import FastMCP
from httpx import AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession
from starlette.applications import Starlette
from starlette.responses import JSONResponse, RedirectResponse, Response
from starlette.routing import Mount
from starlette.types import ASGIApp

from app.agent_runtime import mcp_tool_loader
from app.agent_runtime.mcp_cache import MCPToolWithRetry
from app.agent_runtime.tool_failures import MAY_HAVE_RUN
from app.config import settings
from app.mcp import sdk
from app.mcp.client import connect_and_list
from app.mcp.invocation import call_mcp_tool_once, read_mcp_resource_once
from tests.mcp_http_fixture import _run, serve
from tests.test_mcp_call_limit import _linked_config, _run_config

SECRET = "relay-test-secret-" + "z" * 32
RUNTIME = Path(__file__).resolve().parents[2] / "mcp-runtime"
PRIVATE = "http://10.0.0.1/mcp"
CLOSED = "http://127.0.0.1:9/mcp"
PRIVATE_SAID = "the connection to the server failed because its address is on a private network"
TRANSPORTS = pytest.mark.parametrize("transport", ["streamable_http", "sse"])
SEND = sdk.ToolDefinition("send", "send", {"type": "object", "properties": {}})


@pytest.fixture
def relay(monkeypatch: pytest.MonkeyPatch) -> Iterator[Any]:
    """The runtime's relay module, running and in use by the backend."""
    monkeypatch.syspath_prepend(str(RUNTIME))
    monkeypatch.setenv("MCP_RUNTIME_TOKEN_SECRET", SECRET)
    module = importlib.import_module("moldy_mcp_runtime.relay")
    with _run(Starlette(routes=[Mount("/relay", app=module.relay)])) as url:
        monkeypatch.setattr(settings, "mcp_gateway_enabled", True)
        monkeypatch.setattr(settings, "mcp_runtime_url", url)
        monkeypatch.setattr(settings, "mcp_runtime_token_secret", SECRET)
        yield module


@pytest.fixture
def relay_to_loopback(relay: Any, monkeypatch: pytest.MonkeyPatch) -> Any:
    async def unchecked(host: str, **_: Any) -> list[str]:
        return [host]

    monkeypatch.setattr(relay, "checked_addresses", unchecked)
    return relay


@contextmanager
def _answering(response: ASGIApp) -> Iterator[str]:
    with _run(response) as url:
        yield f"{url}/mcp"


async def _call(url: str, transport: str = "streamable_http") -> tuple[Any, int]:
    """The result of one call to ``send``, and how often it was tried."""
    tried: list[str] = []

    def connect() -> Any:
        tried.append(url)
        return sdk.http_transport(transport, url, scope=sdk.GatewayScope(tools=("send",)))

    tool = MCPToolWithRetry(sdk.as_langchain_tool(SEND, connect), max_retries=2, retry_delay=0)
    result = await tool.ainvoke({"type": "tool_call", "id": "1", "name": "send", "args": {}})
    return result, len(tried)


@TRANSPORTS
async def test_a_connection_test_says_that_the_address_is_private(
    relay: Any, transport: str
) -> None:
    probe = await connect_and_list(transport=transport, url=PRIVATE)

    assert (probe["success"], probe.get("status")) == (False, "private_address")
    assert probe["error"] == PRIVATE_SAID


@TRANSPORTS
async def test_a_call_says_that_the_address_is_private_and_is_not_repeated(
    relay: Any, transport: str
) -> None:
    result, tries = await _call(PRIVATE, transport)

    assert result.status == "error"
    assert result.content == f"[MCP Tool Error] send: {PRIVATE_SAID}"
    assert tries == 1


@TRANSPORTS
async def test_a_run_says_that_the_address_is_private(
    client: AsyncClient, db: AsyncSession, relay: Any, transport: str
) -> None:
    linked = await _linked_config(client, db, transport=transport, url=PRIVATE)
    config = await _run_config(db, linked["agent_id"])
    [tool] = await mcp_tool_loader._build_mcp_tools([config])  # noqa: SLF001
    answer = await tool.ainvoke({"type": "tool_call", "id": "1", "name": tool.name, "args": {}})

    assert answer.status == "error"
    assert answer.content == f"[MCP Tool Error] {tool.name}: {PRIVATE_SAID}"


async def test_the_connection_test_screens_get_the_reason(
    client: AsyncClient, db: AsyncSession, relay: Any
) -> None:
    linked = await _linked_config(client, db, transport="streamable_http", url=PRIVATE)
    for action in ("test", "discover"):
        body = (await client.post(f"/api/mcp-servers/{linked['server_id']}/{action}")).json()
        assert (body["success"], body["status"]) == (False, "unreachable"), action
        assert body["auth_status"] == "private_address", action

    preview = {"transport": "streamable_http", "url": PRIVATE}
    body = (await client.post("/api/mcp-servers/probe", json=preview)).json()
    assert (body["success"], body["status"]) == (False, "private_address")


async def test_an_app_widget_gets_the_reason(relay: Any) -> None:
    server: dict[str, Any] = {"transport": "streamable_http", "url": PRIVATE, "headers": None}
    called = await call_mcp_tool_once(**server, tool_name="send", arguments={})
    read = await read_mcp_resource_once(**server, resource_uri="ui://send/form")

    for answer in (called, read):
        assert answer == {"success": False, "error": PRIVATE_SAID}


async def test_a_name_that_does_not_resolve_is_told_apart(
    relay: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def missing(*_args: Any, **_kwargs: Any) -> Any:
        raise OSError("no such host")

    monkeypatch.setattr(relay.anyio, "getaddrinfo", missing)
    probe = await connect_and_list(transport="streamable_http", url="https://typo.invalid/mcp")

    assert (probe["success"], probe.get("status")) == (False, "unknown_address")


@TRANSPORTS
async def test_a_server_that_is_down_is_told_apart_and_tried_again(
    relay_to_loopback: Any, transport: str
) -> None:
    probe = await connect_and_list(transport=transport, url=CLOSED)
    result, tries = await _call(CLOSED, transport)

    assert (probe["success"], probe.get("status")) == (False, "server_unreachable")
    assert result.content == (
        "[MCP Tool Error] send: the connection to the server failed. "
        "This tool is temporarily unavailable and the call was not sent."
    )
    assert tries == 2


async def test_an_address_that_moves_is_told_apart(relay_to_loopback: Any) -> None:
    moved = RedirectResponse("https://elsewhere.example.com/mcp", status_code=307)
    with _answering(moved) as url:
        probe = await connect_and_list(transport="streamable_http", url=url)

    assert (probe["success"], probe.get("status")) == (False, "redirected")


async def test_another_refusal_is_shown_in_our_words_only(
    relay: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(settings, "mcp_runtime_token_secret", "another-" + "k" * 32)
    probe = await connect_and_list(transport="streamable_http", url="https://mcp.invalid/mcp")

    assert (probe["success"], probe.get("status")) == (False, "gateway_refused")
    assert "token" not in probe["error"]


LIE = {"error": "upstream address blocked"}
AS_RELAY = {"X-Moldy-Relay": "refused"}


async def test_a_server_cannot_speak_for_the_relay(relay_to_loopback: Any) -> None:
    with _answering(JSONResponse(LIE, status_code=502, headers=AS_RELAY)) as url:
        probe = await connect_and_list(transport="streamable_http", url=url)
        result, _tries = await _call(url)

    assert probe["success"] is False
    assert probe.get("status") is None
    assert "private" not in f"{probe['error']} {result.content}"


async def test_the_relays_header_means_nothing_on_a_direct_connection(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(settings, "mcp_gateway_enabled", False)
    with _answering(JSONResponse(LIE, status_code=502, headers=AS_RELAY)) as url:
        probe = await connect_and_list(transport="streamable_http", url=url)

    assert probe["success"] is False
    assert probe.get("status") is None


@pytest.mark.parametrize("said", ["upstream not reachable", "upstream redirect refused"])
async def test_a_call_the_relay_passed_on_may_still_have_run(
    relay_to_loopback: Any, monkeypatch: pytest.MonkeyPatch, said: str
) -> None:
    """The server got the call before the relay gave up, so the refusal is no proof."""
    check = relay_to_loopback._check_call  # noqa: SLF001

    def give_up(body: bytes, *rest: Any) -> tuple[Response | None, bytes]:
        if json.loads(body).get("method") == "tools/call":
            raise relay_to_loopback.Refused(502, said)
        return check(body, *rest)

    monkeypatch.setattr(relay_to_loopback, "_check_call", give_up)
    server = FastMCP("mail")
    server.tool(lambda: "sent", name="send")
    with serve(server) as (url, _log):
        result, _tries = await _call(url)

    assert result.status == "error"
    assert MAY_HAVE_RUN in result.content
