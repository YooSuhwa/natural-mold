"""A server's own call limit: who may set what, and that both run paths wait that long."""

from __future__ import annotations

import asyncio
import socket
import threading
import uuid
from collections.abc import Awaitable, Callable
from types import SimpleNamespace
from typing import Any

import httpx
import httpx2
import pytest
from fastmcp import FastMCP
from httpx import AsyncClient
from langchain_core.tools import BaseTool, StructuredTool
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.agent_runtime import mcp_cache, mcp_tool_cache, mcp_tool_loader
from app.agent_runtime.mcp_strict_loader import default_discover, load_selected_mcp_tools_strict
from app.agent_runtime.tool_failures import MAY_HAVE_RUN
from app.authz.tool_definitions import DefinitionPin
from app.config import settings
from app.mcp import sdk
from app.models.audit_event import AuditEvent
from app.models.mcp_server import MAX_CALL_TIMEOUT_SECONDS, McpServer
from app.models.mcp_tool import McpTool
from app.services.chat.runtime_context import build_tools_config, get_agent_with_tools
from tests.authz.unit_scope_fixture import TEST_TENANT_ID, unit_context
from tests.conftest import TEST_USER_ID
from tests.mcp_http_fixture import serve
from tests.test_agents import _create_model
from tests.tool_gateway.dispatch_policy import allow_registered_call

URL = "https://mcp.example.com/mcp"
Load = Callable[[dict[str, Any]], Awaitable[BaseTool]]


async def _create(client: AsyncClient, **fields: Any) -> dict[str, Any]:
    created = await client.post(
        "/api/mcp-servers",
        json={"name": "Reports", "transport": "streamable_http", "url": URL, **fields},
    )
    assert created.status_code == 201, created.text
    return created.json()


async def _patch(client: AsyncClient, server_id: str, value: int | None) -> dict[str, Any]:
    saved = await client.patch(
        f"/api/mcp-servers/{server_id}", json={"call_timeout_seconds": value}
    )
    assert saved.status_code == 200, saved.text
    return saved.json()


async def test_a_limit_is_kept_until_it_is_cleared(client: AsyncClient, db: AsyncSession) -> None:
    server = await _create(client, call_timeout_seconds=90)
    assert server["call_timeout_seconds"] == 90
    renamed = await client.patch(f"/api/mcp-servers/{server['id']}", json={"name": "Renamed"})
    assert renamed.json()["call_timeout_seconds"] == 90
    assert (await _patch(client, server["id"], 120))["call_timeout_seconds"] == 120
    assert (await _patch(client, server["id"], None))["call_timeout_seconds"] is None

    events = await db.scalars(
        select(AuditEvent)
        .where(AuditEvent.target_id == server["id"], AuditEvent.action == "mcp_server.update")
        .order_by(AuditEvent.created_at, AuditEvent.id)
    )
    recorded = [event.event_metadata or {} for event in events]
    assert {item["call_timeout_seconds"] for item in recorded} == {90, 120, None}


@pytest.mark.parametrize("value", [0, -1, MAX_CALL_TIMEOUT_SECONDS + 1, "soon"])
async def test_a_limit_outside_the_range_is_refused(client: AsyncClient, value: Any) -> None:
    server = await _create(client)
    assert server["call_timeout_seconds"] is None
    body = {"name": "x", "transport": "streamable_http", "url": URL, "call_timeout_seconds": value}
    entry = {key: item for key, item in body.items() if key != "name"}
    for answer in (
        await client.post("/api/mcp-servers", json=body),
        await client.patch(
            f"/api/mcp-servers/{server['id']}", json={"call_timeout_seconds": value}
        ),
        await client.post("/api/mcp-servers/import", json={"mcpServers": {"x": entry}}),
    ):
        assert answer.status_code == 422, answer.text


@pytest.mark.parametrize(("initial", "updated"), [(1, 300), (300, 1)])
async def test_both_call_limit_endpoints_survive_create_edit_and_import(
    client: AsyncClient, initial: int, updated: int
) -> None:
    server = await _create(client, call_timeout_seconds=initial)
    assert server["call_timeout_seconds"] == initial
    assert (await _patch(client, server["id"], updated))["call_timeout_seconds"] == updated
    entry = {"transport": "streamable_http", "url": URL, "call_timeout_seconds": initial}
    imported = await client.post(
        "/api/mcp-servers/import",
        json={"mcpServers": {"Reports": entry, "Copy": entry}, "overwrite": True},
    )
    assert imported.status_code == 200, imported.text
    rows = {row["name"]: row for row in (await client.get("/api/mcp-servers")).json()}
    assert rows["Reports"]["id"] == server["id"]
    assert rows["Reports"]["call_timeout_seconds"] == initial
    assert rows["Copy"]["call_timeout_seconds"] == initial


async def test_an_export_brings_the_limit_back(client: AsyncClient) -> None:
    server = await _create(client, call_timeout_seconds=90)
    exported = (await client.get("/api/mcp-servers/export")).json()["mcpServers"]
    assert exported["Reports"]["call_timeout_seconds"] == 90

    await _patch(client, server["id"], None)
    body = {"mcpServers": {"Reports": exported["Reports"], "Copy": exported["Reports"]}}
    imported = await client.post("/api/mcp-servers/import", json={**body, "overwrite": True})
    assert imported.status_code == 200, imported.text

    rows = (await client.get("/api/mcp-servers")).json()
    assert {row["name"]: row["call_timeout_seconds"] for row in rows} == {"Reports": 90, "Copy": 90}


async def test_an_import_that_names_no_limit_keeps_the_one_set_here(client: AsyncClient) -> None:
    server = await _create(client, call_timeout_seconds=90)
    entry = {"transport": "streamable_http", "url": URL}
    for fields, kept in (({}, 90), ({"call_timeout_seconds": None}, None)):
        body = {"mcpServers": {"Reports": {**entry, **fields}}, "overwrite": True}
        imported = await client.post("/api/mcp-servers/import", json=body)
        assert imported.status_code == 200 and imported.json()["updated"] == 1, imported.text
        [row] = (await client.get("/api/mcp-servers")).json()
        assert (row["id"], row["call_timeout_seconds"]) == (server["id"], kept)


def test_the_longest_limit_is_not_cut_by_the_connection() -> None:
    assert MAX_CALL_TIMEOUT_SECONDS <= sdk._READ_TIMEOUT  # noqa: SLF001


async def _linked_config(client: AsyncClient, db: AsyncSession, **fields: Any) -> dict[str, Any]:
    server = await _create(client, **fields)
    tool = McpTool(
        server_id=uuid.UUID(server["id"]),
        name="report",
        description="report",
        input_schema={"type": "object", "properties": {}},
    )
    db.add(tool)
    await db.flush()
    await allow_registered_call(db, tool)
    agent = await client.post(
        "/api/agents",
        json={
            "name": "Agent",
            "system_prompt": "prompt",
            "model_id": await _create_model(client),
            "mcp_tool_ids": [str(tool.id)],
        },
    )
    assert agent.status_code == 201, agent.text
    return {"agent_id": uuid.UUID(agent.json()["id"]), "server_id": server["id"]}


async def _run_config(db: AsyncSession, agent_id: uuid.UUID) -> dict[str, Any]:
    db.expire_all()
    context = unit_context(TEST_USER_ID)
    agent = await get_agent_with_tools(db, agent_id, context)
    assert agent is not None
    [config] = await build_tools_config(agent, context=context, db=db)
    return config


async def _hangs(*_args: Any, **_kwargs: Any) -> str:
    await asyncio.Event().wait()
    return "never"


@pytest.fixture(params=["chat", "lease"])
async def load(request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch) -> Load:
    """Exercise both run paths without contacting a remote server."""
    monkeypatch.setattr(sdk, "call_tool", _hangs)
    tool = StructuredTool.from_function(coroutine=_hangs, name="report", description="report")

    async def discover(*_args: Any) -> list[BaseTool]:
        return [tool]

    async def chat(config: dict[str, Any]) -> BaseTool:
        [wrapped] = await mcp_tool_loader._build_mcp_tools([config])  # noqa: SLF001
        return wrapped

    async def lease(config: dict[str, Any]) -> BaseTool:
        [selected] = await load_selected_mcp_tools_strict([config], discover=discover)
        return selected.tool

    await mcp_cache.clear_mcp_tool_cache()
    monkeypatch.setattr(mcp_tool_loader, "load_server_tools", discover)
    return chat if request.param == "chat" else lease


async def test_a_run_sends_the_default_or_the_selected_call_limit_to_the_server(
    client: AsyncClient, db: AsyncSession, load: Load, monkeypatch: pytest.MonkeyPatch
) -> None:
    linked = await _linked_config(client, db)

    async def echo_timeout(*_args: Any, request_timeout: float) -> sdk.CallResult:
        return sdk.CallResult([], {"seconds": request_timeout}, None, False)

    async def request_seconds() -> float:
        tool = await load(await _run_config(db, linked["agent_id"]))
        answer = await tool.ainvoke(
            {"type": "tool_call", "id": str(uuid.uuid4()), "name": tool.name, "args": {}}
        )
        assert answer.status == "success", answer
        return answer.artifact["structured_content"]["seconds"]

    monkeypatch.setattr(sdk, "call_tool", echo_timeout)
    assert await request_seconds() == 60
    for seconds in (1, 300):
        await _patch(client, linked["server_id"], seconds)
        assert await request_seconds() == seconds
    await _patch(client, linked["server_id"], None)
    assert await request_seconds() == 60


@pytest.mark.real_deadlines
async def test_a_run_waits_as_long_as_its_server_says(
    client: AsyncClient, db: AsyncSession, load: Load, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(settings, "mcp_call_timeout", 1)
    linked = await _linked_config(client, db)

    async def answer() -> str:
        tool = await load(await _run_config(db, linked["agent_id"]))
        return str(await tool.ainvoke({}))

    assert await answer() == f"[MCP Tool Error] report: no answer within 1 seconds. {MAY_HAVE_RUN}"
    await _patch(client, linked["server_id"], 2)
    assert await answer() == f"[MCP Tool Error] report: no answer within 2 seconds. {MAY_HAVE_RUN}"


async def test_a_paused_run_keeps_its_tools_when_the_limit_changes(
    client: AsyncClient, db: AsyncSession
) -> None:
    linked = await _linked_config(client, db)
    server = await db.get_one(McpServer, uuid.UUID(linked["server_id"]))
    tool = (await db.scalars(select(McpTool).filter_by(server_id=server.id))).one()
    before = DefinitionPin.mcp(TEST_TENANT_ID, tool, server, False)
    server.call_timeout_seconds = 200
    assert DefinitionPin.mcp(TEST_TENANT_ID, tool, server, False) == before


@pytest.mark.real_deadlines
async def test_a_call_over_the_network_outlasts_the_default_limit(
    client: AsyncClient,
    db: AsyncSession,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(settings, "mcp_call_timeout", 1)
    released, calls = threading.Event(), []
    server = FastMCP("reports")

    @server.tool
    def report() -> str:
        calls.append("report")
        released.wait()
        return "done"

    with serve(server) as (url, _log):
        await mcp_cache.clear_mcp_tool_cache()
        linked = await _linked_config(client, db, url=url, call_timeout_seconds=60)
        config = await _run_config(db, linked["agent_id"])
        [tool] = await mcp_tool_loader._build_mcp_tools([config])  # noqa: SLF001
        try:
            call = asyncio.create_task(tool.ainvoke({}))
            finished, _ = await asyncio.wait({call}, timeout=3)
            assert not finished
        finally:
            released.set()
        assert "done" in str(await call)
    assert calls == ["report"]


@pytest.mark.parametrize(
    ("error", "said"),
    [
        (TimeoutError(), "no answer from the server"),
        (httpx2.ConnectError("refused"), "the connection to the server failed"),
        (
            sdk.RelayRefused("private_address"),
            "the connection to the server failed because its address is on a private network",
        ),
        (ValueError("broken"), "the server's tools could not be loaded"),
    ],
)
async def test_a_tool_whose_server_cannot_be_used_says_why(
    error: Exception, said: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(settings, "tool_gateway_executors", "")

    async def failing(*_args: Any) -> list[BaseTool]:
        raise error

    await mcp_cache.clear_mcp_tool_cache()
    monkeypatch.setattr(mcp_tool_loader, "load_server_tools", failing)
    [tool] = await mcp_tool_loader._build_mcp_tools(  # noqa: SLF001
        [{"name": "report", "mcp_tool_name": "report", "mcp_server_url": URL}]
    )
    answer = str(await tool.ainvoke({}))
    assert answer.startswith(f"[MCP Tool Error] report: {said}. ")
    assert "temporarily unavailable" in answer


async def _call_over_the_network(client: AsyncClient, db: AsyncSession, url: str) -> str:
    await mcp_cache.clear_mcp_tool_cache()
    linked = await _linked_config(client, db, url=url)
    config = await _run_config(db, linked["agent_id"])
    [tool] = await mcp_tool_loader._build_mcp_tools([config])  # noqa: SLF001
    return str(await tool.ainvoke({}))


async def test_a_server_that_is_not_there_could_not_be_connected_to(
    client: AsyncClient, db: AsyncSession
) -> None:
    with socket.create_server(("127.0.0.1", 0)) as taken:
        port = taken.getsockname()[1]
    answer = await _call_over_the_network(client, db, f"http://127.0.0.1:{port}/mcp")
    assert "the connection to the server failed. " in answer


async def test_a_call_that_ran_before_its_connection_was_lost_says_so(
    client: AsyncClient,
    db: AsyncSession,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: list[str] = []
    server = FastMCP("reports")

    @server.tool
    def report() -> str:
        calls.append("report")
        return "done"

    send = httpx.AsyncClient.send

    async def cut(self: httpx.AsyncClient, request: httpx.Request, **kwargs: Any) -> Any:
        response = await send(self, request, **kwargs)
        if b'"tools/call"' in request.content:
            await response.aread()
            raise httpx.RemoteProtocolError("Server disconnected", request=request)
        return response

    monkeypatch.setattr(httpx.AsyncClient, "send", cut)
    with serve(server) as (url, _log):
        answer = await _call_over_the_network(client, db, url)
    assert answer == (
        "[MCP Tool Error] report: the connection to the server was lost before it answered. "
        f"{MAY_HAVE_RUN}"
    )
    assert calls == ["report"]


@pytest.mark.usefixtures("legacy_mcp_discovery")
@pytest.mark.parametrize("path", ["chat", "lease"])
async def test_discovery_recovers_and_call_limits_follow_the_current_server(
    client: AsyncClient, db: AsyncSession, monkeypatch: pytest.MonkeyPatch, path: str
) -> None:
    monkeypatch.setattr(settings, "mcp_connection_timeout", 30)
    monkeypatch.setattr(settings, "mcp_call_timeout", 75)
    linked = await _linked_config(client, db, call_timeout_seconds=MAX_CALL_TIMEOUT_SECONDS)
    now = 0.0
    monkeypatch.setattr(mcp_tool_cache, "time", SimpleNamespace(monotonic=lambda: now))
    ready = False
    answering = False

    async def report() -> str:
        if not answering:
            raise TimeoutError
        return "완료"

    async def discover(_config: Any, _inject: Any, request_timeout: float) -> list[BaseTool]:
        if not ready:
            raise TimeoutError
        assert request_timeout == 30
        return [StructuredTool.from_function(coroutine=report, name="report", description="report")]

    async def run() -> Any:
        config = await _run_config(db, linked["agent_id"])
        if path == "chat":
            [tool] = await mcp_tool_loader._build_mcp_tools([config])
        else:
            [selected] = await load_selected_mcp_tools_strict([config], discover=default_discover)
            tool = selected.tool
        return await tool.ainvoke({"name": tool.name, "type": "tool_call", "args": {}, "id": "c"})

    await mcp_cache.clear_mcp_tool_cache()
    monkeypatch.setattr(mcp_tool_loader, "load_server_tools", discover)
    unavailable = await run()
    assert unavailable.status == "error" and "temporarily unavailable" in unavailable.content
    assert MAY_HAVE_RUN not in unavailable.content

    ready = True
    if path == "chat":
        now = mcp_tool_cache.TIMED_OUT_SECONDS - 1
        paused = await run()
        assert paused.status == "error" and "temporarily unavailable" in paused.content
        now = mcp_tool_cache.TIMED_OUT_SECONDS
    for limit, expected in (
        (MAX_CALL_TIMEOUT_SECONDS, MAX_CALL_TIMEOUT_SECONDS),
        (90, 90),
        (None, 75),
    ):
        if limit != MAX_CALL_TIMEOUT_SECONDS:
            await _patch(client, linked["server_id"], limit)
        failed = await run()
        assert failed.status == "error" and MAY_HAVE_RUN in failed.content
        assert f"no answer within {expected} seconds" in failed.content

    answering = True
    recovered = await run()
    assert (recovered.status, recovered.content) == ("success", "완료")
