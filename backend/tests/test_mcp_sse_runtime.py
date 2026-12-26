"""A server registered as SSE is reached over SSE in a run, on both run paths."""

from __future__ import annotations

import asyncio
import uuid
from collections.abc import AsyncIterator, Awaitable, Callable, Iterator
from contextlib import asynccontextmanager
from typing import Any

import pytest
from fastmcp import FastMCP
from httpx import AsyncClient
from langchain_core.tools import BaseTool
from mcp.shared.exceptions import MCPError
from mcp.types import CONNECTION_CLOSED
from sqlalchemy.ext.asyncio import AsyncSession

from app.agent_runtime import mcp_cache, mcp_tool_loader
from app.agent_runtime.mcp_preparation import prepare_mcp_tools
from app.agent_runtime.mcp_strict_loader import default_discover, load_selected_mcp_tools_strict
from app.agent_runtime.tool_failures import MAY_HAVE_RUN
from app.mcp import sdk
from app.models.mcp_server import McpServer
from app.services.chat.runtime_context import build_tools_config, get_agent_with_tools
from tests.authz.unit_scope_fixture import unit_context
from tests.conftest import TEST_USER_ID
from tests.mcp_http_fixture import refusing, refusing_sse_calls, serve
from tests.test_agents import _create_model
from tests.test_mcp_call_limit import _linked_config, _run_config
from tests.tool_gateway.dispatch_policy import allow_registered_call

Load = Callable[[dict[str, Any]], Awaitable[BaseTool]]


async def _chat(config: dict[str, Any]) -> BaseTool:
    [tool] = await mcp_tool_loader._build_mcp_tools([config])  # noqa: SLF001
    return tool


async def _lease(config: dict[str, Any]) -> BaseTool:
    [selected] = await load_selected_mcp_tools_strict([config], discover=default_discover)
    return selected.tool


@pytest.fixture
def calls() -> list[str]:
    return []


@pytest.fixture
def server(calls: list[str]) -> FastMCP:
    reports = FastMCP("reports")

    @reports.tool
    def report() -> str:
        calls.append("report")
        return "done"

    return reports


@pytest.fixture(autouse=True)
async def _no_cached_tools() -> None:
    await mcp_cache.clear_mcp_tool_cache()


@pytest.fixture
def sse_url(server: FastMCP) -> Iterator[str]:
    with serve(server, "sse") as (url, _log):
        yield url


async def test_an_sse_server_can_be_registered_and_used(
    client: AsyncClient, db: AsyncSession, sse_url: str, calls: list[str]
) -> None:
    created = await client.post(
        "/api/mcp-servers", json={"name": "Reports", "transport": "sse", "url": sse_url}
    )
    assert created.status_code == 201, created.text
    found = (await client.post(f"/api/mcp-servers/{created.json()['id']}/discover")).json()
    assert (found["success"], found["status"]) == (True, "connected"), found
    [tool] = found["tools"]
    approved = await client.post(
        f"/api/mcp-servers/{created.json()['id']}/tools/{tool['id']}/review",
        json={"decision": "approve", "fingerprint": tool["pending_version"]["fingerprint"]},
    )
    assert approved.status_code == 200, approved.text
    agent = await client.post(
        "/api/agents",
        json={
            "name": "Agent",
            "system_prompt": "prompt",
            "model_id": await _create_model(client),
            "mcp_tool_ids": [tool["id"]],
        },
    )
    assert agent.status_code == 201, agent.text
    from app.models import McpTool

    loaded = await _chat(await _run_config(db, uuid.UUID(agent.json()["id"])))
    assert "승인이 필요합니다" in str(await loaded.ainvoke({}))
    assert not calls
    await allow_registered_call(db, await db.get_one(McpTool, uuid.UUID(tool["id"])))
    assert "done" in str(await loaded.ainvoke({}))
    assert calls == ["report"]


@pytest.mark.parametrize("load", [_chat, _lease])
async def test_a_run_uses_the_tools_of_an_sse_server(
    client: AsyncClient, db: AsyncSession, load: Load, sse_url: str, calls: list[str]
) -> None:
    linked = await _linked_config(client, db, transport="sse", url=sse_url)
    tool = await load(await _run_config(db, linked["agent_id"]))
    assert "done" in str(await tool.ainvoke({}))
    assert calls == ["report"]


async def test_a_worker_drops_the_tools_it_loaded_over_the_former_transport(
    client: AsyncClient, db: AsyncSession, sse_url: str, calls: list[str]
) -> None:
    """The API process clears its own cache on an edit, never that of the chat workers."""
    linked = await _linked_config(client, db, transport="sse", url=sse_url)
    config = await _run_config(db, linked["agent_id"])
    assert "done" in str(await (await _chat(config)).ainvoke({}))

    edited = await _chat({**config, "mcp_server_transport": "streamable_http"})
    result = await edited.ainvoke({"type": "tool_call", "name": edited.name, "id": "2", "args": {}})
    assert result.status == "error"
    assert "도구 정보가 바뀌었습니다" in result.content
    assert calls == ["report"]


async def test_a_call_that_ran_before_its_connection_was_lost_says_so(
    client: AsyncClient, db: AsyncSession, server: FastMCP, calls: list[str]
) -> None:
    with serve(server, "sse", drop=b"done") as (url, _log):
        linked = await _linked_config(client, db, transport="sse", url=url)
        tool = await _chat(await _run_config(db, linked["agent_id"]))
        answer = await tool.ainvoke({})
    assert answer == (
        "[MCP Tool Error] report: the connection to the server was lost before it answered. "
        f"{MAY_HAVE_RUN}"
    )
    assert calls == ["report"]


@pytest.mark.parametrize(
    ("message", "closed"), [("Connection closed", True), ("no such ticket", False)]
)
def test_a_servers_own_error_is_not_a_lost_connection(message: str, closed: bool) -> None:
    assert sdk.connection_closed(MCPError(CONNECTION_CLOSED, message)) is closed


async def test_an_sse_server_that_refuses_the_account_asks_to_connect_it_again(
    client: AsyncClient, db: AsyncSession
) -> None:
    with refusing(401, 'Bearer error="invalid_token"') as url:
        linked = await _linked_config(client, db, transport="sse", url=url)
        tool = await _chat(await _run_config(db, linked["agent_id"]))
        answer = await tool.ainvoke({"type": "tool_call", "id": "1", "name": tool.name, "args": {}})
    assert answer.status == "error"
    assert "mcp_auth_error" in str(answer.artifact)


@pytest.mark.parametrize(
    ("status", "said"), [(401, "mcp_auth_error"), (500, "MCP server answered HTTP 500")]
)
async def test_a_refused_call_is_not_waited_for(
    client: AsyncClient,
    db: AsyncSession,
    server: FastMCP,
    calls: list[str],
    status: int,
    said: str,
) -> None:
    with refusing_sse_calls(server, status) as url:
        linked = await _linked_config(client, db, transport="sse", url=url)
        tool = await _chat(await _run_config(db, linked["agent_id"]))
        answer = await tool.ainvoke({"type": "tool_call", "id": "1", "name": tool.name, "args": {}})
    assert said in f"{answer.content} {answer.artifact}"
    assert calls == []


async def test_a_legacy_stdio_server_with_an_address_is_not_used_for_chat_or_leases(
    client: AsyncClient,
    db: AsyncSession,
    server: FastMCP,
    calls: list[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def no_stdio(*_args: Any, **_kwargs: Any) -> None:
        pytest.fail("A legacy stdio server must not start a local process")

    monkeypatch.setattr(sdk, "stdio_transport", no_stdio)
    with serve(server) as (url, log):
        linked = await _linked_config(client, db, url=url)
        config = await _run_config(db, linked["agent_id"])
        chat = await _chat(config)
        leased = await _lease(config)
        legacy = await db.get_one(McpServer, uuid.UUID(linked["server_id"]))
        legacy.transport = "stdio"
        legacy.command = "unused"
        await db.commit()
        db.expire_all()
        context = unit_context(TEST_USER_ID)
        agent = await get_agent_with_tools(db, linked["agent_id"], context)
        assert agent is not None
        assert await build_tools_config(agent, context=context, db=db) == []

        await db.refresh(legacy)
        legacy_config = {**config, "mcp_server_transport": legacy.transport}
        assert await mcp_tool_loader._build_mcp_tools([legacy_config]) == []
        prepared = await prepare_mcp_tools([legacy_config], per_server_timeout=30, total_timeout=60)
        assert not prepared.tools

        for path, tool in (("chat", chat), ("lease", leased)):
            call = {"type": "tool_call", "name": tool.name, "id": path, "args": {}}
            result = await tool.ainvoke(call)
            assert result.status == "error", path
            assert "도구 정보가 바뀌었습니다" in result.content, path
    assert not log.headers
    assert calls == []


@pytest.mark.parametrize("closing", [False, True])
async def test_a_refusal_after_the_answer_does_not_undo_it(
    monkeypatch: pytest.MonkeyPatch, closing: bool
) -> None:
    transport = sdk.http_transport("sse", "http://127.0.0.1:1/sse")
    exchange = sdk._EXCHANGES[transport]  # noqa: SLF001

    def refuse() -> None:
        if exchange.stop is not None:
            exchange.stop()

    @asynccontextmanager
    async def connected(*_args: Any) -> AsyncIterator[str]:
        yield "client"
        if closing:
            refuse()
        for _ in range(5):
            await asyncio.sleep(0)

    monkeypatch.setattr(sdk, "_client", connected)
    async with sdk.session(transport):
        if not closing:
            refuse()
