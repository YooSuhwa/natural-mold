"""A gateway can report an ambiguous write without exposing the MCP server's text."""

from __future__ import annotations

import json
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from types import SimpleNamespace
from typing import Any

import httpx
import pytest
from langchain_core.tools import BaseTool, StructuredTool
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.agent_runtime import mcp_tool_loader
from app.agent_runtime.mcp_preparation import prepare_mcp_tools
from app.agent_runtime.tool_failures import MAY_HAVE_RUN
from app.mcp import decisions, sdk
from app.models import AuditEvent
from app.tool_gateway.langchain import GatewayTool
from tests.test_mcp_call_limit import _linked_config, _run_config
from tests.test_tool_failures import _load
from tests.tool_gateway.write_notices import NOTICE, stream_failure


@pytest.mark.parametrize("leased", [True, False], ids=["lease", "chat"])
@pytest.mark.parametrize(
    ("failure", "kind"),
    [
        ("disconnect", "disconnected"),
        ("timeout", "timeout"),
        ("rejected", None),
        ("offline", None),
        ("503", "unconfirmed"),
        ("408", "unconfirmed"),
        ("404", None),
    ],
)
async def test_approved_mcp_write_keeps_one_public_result_and_one_audit_decision(
    client: httpx.AsyncClient,
    db: AsyncSession,
    monkeypatch: pytest.MonkeyPatch,
    leased: bool,
    failure: str,
    kind: str | None,
) -> None:
    linked = await _linked_config(client, db)
    config = await _run_config(db, linked["agent_id"])
    received: list[str] = []

    async def submit(name: str, args: dict[str, Any], *, raise_on_error: bool) -> None:
        received.append(name)
        if failure == "timeout":
            raise TimeoutError
        if failure == "disconnect":
            raise httpx.RemoteProtocolError("private-detail")
        if failure == "rejected":
            raise sdk.ToolAnsweredError("private-detail " + NOTICE)
        request = httpx.Request("POST", "https://example.invalid/private-detail")
        raise sdk.ServerRefusal(
            "private-detail",
            request=request,
            response=httpx.Response(int(failure)),
            first_request=True,
        )

    @asynccontextmanager
    async def session(_transport: Any) -> AsyncIterator[SimpleNamespace]:
        if failure == "offline":
            raise httpx.ConnectError("private-detail")
        yield SimpleNamespace(call_tool=submit)

    monkeypatch.setattr(sdk, "session", session)
    if leased:
        lease = await prepare_mcp_tools([config], per_server_timeout=30, total_timeout=60)
        [selection] = lease.tools
        tool = selection.tool
    else:
        [tool] = await mcp_tool_loader._build_mcp_tools([config])
    assert isinstance(tool, GatewayTool)
    assert not received
    answer = await stream_failure(tool, kind)
    assert (MAY_HAVE_RUN in answer.content) == bool(kind)
    assert received == ([] if failure == "offline" else ["report"])
    event = (await db.scalars(select(AuditEvent).filter_by(action=decisions.ACTION))).one()
    assert event.target_id == config["mcp_tool_id"] and event.outcome == "failure"
    metadata = event.event_metadata or {}
    assert metadata["attempts"] == 1
    assert metadata.get("may_have_run", False) is bool(kind)
    assert "private-detail" not in json.dumps(metadata)


@pytest.mark.parametrize("path", ["chat", "lease"])
async def test_removing_mcp_from_the_gateway_preserves_the_write_notice(
    path: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    received: list[str] = []

    async def discover(host: str) -> list[BaseTool]:
        async def send() -> str:
            received.append(host)
            raise httpx.RemoteProtocolError("private-detail")

        name = "send" if host == "two" else "search"
        return [StructuredTool.from_function(coroutine=send, name=name, description=name)]

    tools = await _load(path, monkeypatch, discover)
    tool = tools["send"]
    assert not isinstance(tool, GatewayTool)
    answer = await stream_failure(tool, "disconnected")
    assert MAY_HAVE_RUN in answer.content
    assert received == ["two"]
