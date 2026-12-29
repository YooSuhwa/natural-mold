"""A gateway can report an ambiguous write without exposing the MCP server's text."""

from __future__ import annotations

import json
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from types import SimpleNamespace
from typing import Any

import httpx
import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.agent_runtime import mcp_tool_loader
from app.agent_runtime.mcp_preparation import prepare_mcp_tools
from app.agent_runtime.tool_failures import MAY_HAVE_RUN
from app.config import settings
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

    async def submit(name: str, args: dict[str, Any]) -> None:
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
        yield SimpleNamespace(call_tool_mcp=submit)

    monkeypatch.setattr(sdk, "session", session)
    if leased:
        lease = await prepare_mcp_tools([config])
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
async def test_retired_executor_setting_keeps_mcp_write_notices_on_the_gateway(
    path: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("TOOL_GATEWAY_EXECUTORS", "http")
    assert not hasattr(type(settings)(), "tool_gateway_executors")
    opened: list[str] = []
    received: list[tuple[str, str]] = []

    async def connect(host: str) -> None:
        opened.append(host)

    def disconnect(host: str, name: str) -> None:
        received.append((host, name))
        raise httpx.RemoteProtocolError("private-detail")

    tools = await _load(path, monkeypatch, connect, on_call=disconnect)
    tool = tools["send"]
    assert isinstance(tool, GatewayTool) and tool.descriptor.executor == "mcp"
    assert not opened and not received
    answer = await stream_failure(tool, "disconnected")
    assert MAY_HAVE_RUN in answer.content and "private-detail" not in answer.content
    assert opened == ["two"] and received == [("two", "send")]
