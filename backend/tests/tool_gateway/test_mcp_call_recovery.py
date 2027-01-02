"""An approved tool stays listed during an outage, but each call needs a live target."""

from __future__ import annotations

import json
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock
from uuid import UUID

import httpx2
import pytest
from httpx import AsyncClient
from langchain_core.messages import ToolMessage
from langchain_core.tools import BaseTool
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.agent_runtime import mcp_tool_loader
from app.agent_runtime.mcp_preparation import prepare_mcp_tools
from app.agent_runtime.tool_failures import MAY_HAVE_RUN
from app.config import settings
from app.mcp import sdk
from app.models import McpServer, McpTool, ResourcePolicy
from app.tool_gateway.langchain import GatewayTool
from tests.test_mcp_call_limit import Load, _linked_config, _patch, _run_config
from tests.tool_gateway.dispatch_policy import allow_registered_call


@pytest.fixture(params=["chat", "lease"])
def registered_tool(request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch) -> Load:
    async def no_discovery(*_args: Any, **_kwargs: Any) -> None:
        pytest.fail("An agent must load the approved definition without asking the server.")

    monkeypatch.setattr(sdk, "discover", no_discovery)

    async def load(config: dict[str, Any]) -> BaseTool:
        if request.param == "chat":
            [tool] = await mcp_tool_loader._build_mcp_tools([config])
        else:
            lease = await prepare_mcp_tools([config])
            [selected] = lease.tools
            tool = selected.tool
        assert isinstance(tool, GatewayTool)
        assert tool.descriptor.resource_key == f"mcp:{config['mcp_tool_id']}"
        assert tool.name == tool.description == "report"
        return tool

    return load


async def _invoke(tool: BaseTool, call_id: str) -> ToolMessage:
    result = await tool.ainvoke({"type": "tool_call", "name": "report", "id": call_id, "args": {}})
    assert isinstance(result, ToolMessage)
    assert result.tool_call_id == call_id and result.name == "report"
    return result


async def test_an_outage_distinguishes_unsent_and_unanswered_calls_until_recovery(
    client: AsyncClient, db: AsyncSession, registered_tool: Load, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(settings, "mcp_connection_timeout", 30)
    monkeypatch.setattr(settings, "mcp_call_timeout", 75)
    linked = await _linked_config(client, db, call_timeout_seconds=300)
    connection_error: Exception | None = None
    answering = False

    async def report(name: str, arguments: dict[str, Any]) -> sdk.CallResult:
        assert (name, arguments) == ("report", {})
        if not answering:
            raise TimeoutError
        return sdk.CallResult([], {"결과": "보고서 작성 완료"}, None, False)

    @asynccontextmanager
    async def session(_transport: Any) -> AsyncIterator[SimpleNamespace]:
        if connection_error is not None:
            raise connection_error
        yield SimpleNamespace(call_tool_mcp=report)

    monkeypatch.setattr(sdk, "session", session)
    send = AsyncMock(wraps=sdk.call_tool)
    monkeypatch.setattr(sdk, "call_tool", send)
    tool = await registered_tool(await _run_config(db, linked["agent_id"]))
    send.assert_not_awaited()
    for outage, cause in (
        (httpx2.ConnectError("offline"), "the connection to the server failed"),
        (TimeoutError(), "no answer within 300 seconds"),
    ):
        connection_error = outage
        offline = await _invoke(tool, type(outage).__name__)
        assert offline.status == "error"
        assert cause in offline.content
        assert "temporarily unavailable and the call was not sent" in offline.content
        assert MAY_HAVE_RUN not in offline.content
        assert send.await_args and send.await_args.kwargs["request_timeout"] == 300

    connection_error = None
    for limit, expected in ((300, 300), (90, 90), (None, 75)):
        if limit != 300:
            await _patch(client, linked["server_id"], limit)
            tool = await registered_tool(await _run_config(db, linked["agent_id"]))
        answering = False
        failed = await _invoke(tool, f"unanswered-{expected}")
        assert failed.status == "error"
        assert (
            failed.content
            == f"[MCP Tool Error] report: no answer within {expected} seconds. {MAY_HAVE_RUN}"
        )
        assert send.await_args and send.await_args.kwargs["request_timeout"] == expected

        answering = True
        recovered = await _invoke(tool, f"recovered-{expected}")
        assert recovered.status == "success"
        assert json.loads(recovered.text) == {"결과": "보고서 작성 완료"}
        assert send.await_args and send.await_args.kwargs["request_timeout"] == expected


async def test_a_missing_tool_recovers_after_a_failed_catalog_refresh(
    client: AsyncClient, db: AsyncSession, registered_tool: Load, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(settings, "mcp_connection_timeout", 31)
    linked = await _linked_config(client, db, call_timeout_seconds=300)
    config = await _run_config(db, linked["agent_id"])
    tool = await registered_tool(config)
    row = await db.get_one(McpTool, UUID(config["mcp_tool_id"]))
    original = row.approved_fingerprint
    available = False

    async def report(
        _transport: Any, name: str, _args: Any, *, request_timeout: float
    ) -> sdk.CallResult:
        assert request_timeout == 300
        if not available:
            raise sdk.answered_error(name, f"Unknown tool: {name}")
        return sdk.CallResult([], {"결과": "보고서 복구 완료"}, None, False)

    refresh = AsyncMock(side_effect=TimeoutError)
    monkeypatch.setattr(sdk, "call_tool", report)
    monkeypatch.setattr(sdk, "discover", refresh)
    missing = await _invoke(tool, "missing")
    assert missing.status == "error" and "Unknown tool: report" in missing.content
    assert MAY_HAVE_RUN not in missing.content
    assert refresh.await_args and refresh.await_args.kwargs["request_timeout"] == 31
    await db.refresh(row)
    assert row.approved_fingerprint == original and row.pending_definition is None

    refresh.side_effect = None
    refresh.return_value = (
        sdk.ServerInfo(),
        [sdk.ToolDefinition("report", "report", {"type": "object", "properties": {}})],
    )
    retry = await _invoke(tool, "refresh")
    assert retry.status == "error" and "Unknown tool: report" in retry.content
    await db.refresh(row)
    assert row.approved_fingerprint and row.pending_definition is None
    available = True
    recovered = await _invoke(tool, "available")
    assert recovered.status == "success"
    assert json.loads(recovered.text) == {"결과": "보고서 복구 완료"}


async def test_a_prepared_tool_obeys_policy_and_only_the_new_connection_can_resume(
    client: AsyncClient, db: AsyncSession, registered_tool: Load, monkeypatch: pytest.MonkeyPatch
) -> None:
    linked = await _linked_config(client, db)
    config = await _run_config(db, linked["agent_id"])
    tool = await registered_tool(config)
    policy = (
        await db.scalars(
            select(ResourcePolicy).filter_by(
                tenant_id=UUID(config["tenant_id"]),
                org_id=None,
                resource_key=f"mcp:{config['mcp_tool_id']}",
            )
        )
    ).one()
    server = await db.get_one(McpServer, UUID(linked["server_id"]))
    new_url = "https://reports.example.test/updated"

    def transport(kind: str, url: str, *_args: Any, **_kwargs: Any) -> tuple[str, str]:
        return kind, url

    async def call(
        target: tuple[str, str], name: str, *_args: Any, **_kwargs: Any
    ) -> sdk.CallResult:
        if target != ("streamable_http", new_url) or name != "report":
            pytest.fail("A withdrawn connection must never receive a request.")
        return sdk.CallResult([], {"결과": "새 보고서"}, None, False)

    monkeypatch.setattr(sdk, "http_transport", transport)
    send = AsyncMock(side_effect=call)
    monkeypatch.setattr(sdk, "call_tool", send)
    policy.enabled = False
    await db.commit()
    denied = await _invoke(tool, "blocked")
    assert (
        denied.status == "error" and "사용할 권한이 없어 요청을 보내지 않았습니다" in denied.content
    )
    send.assert_not_awaited()

    policy.enabled = True
    server.url = new_url
    await allow_registered_call(db, await db.get_one(McpTool, UUID(config["mcp_tool_id"])))
    stale = await _invoke(tool, "old-target")
    assert stale.status == "error" and "등록된 정보가 바뀌었습니다" in stale.content
    send.assert_not_awaited()

    refreshed = await registered_tool(await _run_config(db, linked["agent_id"]))
    current = await _invoke(refreshed, "approved-target")
    assert current.status == "success"
    assert json.loads(current.text) == {"결과": "새 보고서"}
