"""``app.mcp.sdk`` against a real MCP server over HTTP (tests/mcp_http_fixture.py)."""

from __future__ import annotations

import asyncio
import base64
import copy
import re
import traceback
from contextlib import asynccontextmanager
from types import SimpleNamespace
from unittest.mock import Mock

import httpx
import httpx2
import pytest
from fastmcp import FastMCP
from fastmcp.exceptions import ToolError
from fastmcp.tools.base import ToolResult
from jsonschema import Draft202012Validator
from mcp.shared.exceptions import MCPError
from mcp.types import AudioContent

from app.agent_runtime.mcp_auth_errors import classify_mcp_error
from app.agent_runtime.mcp_cache import MCPToolWithRetry, _unwrap_mcp_result_artifact
from app.config import settings
from app.mcp import sdk
from tests.authz.f12_mock_mcp import SERVER_URL, MockMcpServer
from tests.authz.f12_mock_mcp import status as http_status
from tests.mcp_http_fixture import EXPIRED, refusing, refusing_the_reconnect, serve

CHALLENGE = 'Bearer error="insufficient_scope", scope="write"'


def _echo_server() -> FastMCP:
    server = FastMCP("echo")

    @server.tool(annotations={"readOnlyHint": True})
    def lookup(query: str, api_key: str) -> dict[str, str]:
        return {"query": query, "api_key": api_key}

    return server


async def test_argument_auth_is_merged_into_the_call_and_hidden_from_the_model() -> None:
    with serve(_echo_server()) as (url, _log):
        transport = lambda: sdk.http_transport("streamable_http", url)  # noqa: E731
        _info, [definition] = await sdk.discover(transport())
        tool = sdk.as_langchain_tool(definition, transport, inject={"api_key": "k-123"})

        assert set(tool.args) == {"query"}
        content, artifact = await tool.coroutine(query="moldy")  # type: ignore[misc]

    restored, _result_meta = _unwrap_mcp_result_artifact(artifact)
    assert restored == {"structured_content": {"query": "moldy", "api_key": "k-123"}}
    assert tool.metadata is not None and tool.metadata["readOnlyHint"] is True
    assert "read_only_hint" not in tool.metadata
    assert content and content[0]["type"] == "text"


def test_an_empty_list_a_server_writes_as_null_inside_an_argument_is_readable() -> None:
    """A model provider refuses the whole request over one schema it cannot read."""
    line = {"type": "object", "properties": None, "required": None}
    stored = {
        "type": "object",
        "properties": {
            "required": {"type": "boolean", "required": True},
            "properties": {"type": "array", "items": line},
            "order": {"anyOf": [line, {"type": "null"}], "default": {"required": None}},
        },
        "$defs": {"line": line},
        "additionalProperties": line,
        "dependentRequired": {"properties": ["order"], "required": ["order"]},
    }
    before = copy.deepcopy(stored)
    shown = sdk.model_schema(stored)
    Draft202012Validator.check_schema(shown)
    assert list(shown["properties"]) == ["required", "properties", "order"]
    assert shown["properties"]["order"]["default"] == {"required": None}
    assert shown["dependentRequired"] == stored["dependentRequired"]
    assert stored == before


async def test_the_model_cannot_override_injected_auth() -> None:
    with serve(_echo_server()) as (url, _log):
        transport = lambda: sdk.http_transport("streamable_http", url)  # noqa: E731
        _info, [definition] = await sdk.discover(transport())
        tool = sdk.as_langchain_tool(definition, transport, inject={"api_key": "k-123"})
        _content, artifact = await tool.coroutine(query="q", api_key="from-model")  # type: ignore[misc]

    restored, _result_meta = _unwrap_mcp_result_artifact(artifact)
    assert restored == {"structured_content": {"query": "q", "api_key": "k-123"}}


@pytest.mark.parametrize("status", [401, 403])
async def test_an_http_refusal_keeps_its_status_and_challenge(status: int) -> None:
    with refusing(status, CHALLENGE) as url, pytest.raises(httpx.HTTPStatusError) as caught:
        await sdk.discover(sdk.http_transport("streamable_http", url))

    error = classify_mcp_error(caught.value)
    status = caught.value.response.status_code
    assert error is not None and error.status_code == status in (401, 403)
    assert caught.value.response.headers["WWW-Authenticate"] == CHALLENGE
    if status == 403:
        assert error.kind == "insufficient_scope"


async def test_the_traceback_of_a_refusal_leaves_out_the_query_of_the_address() -> None:
    with refusing(404, "") as url:
        address = f"{url}?key=s3cret"
        with pytest.raises(sdk.ServerRefusal) as refused:
            await sdk.discover(sdk.http_transport("sse", address))
    assert "s3cret" not in "".join(traceback.format_exception(refused.value))


async def test_only_a_refusal_of_the_first_request_shows_the_call_was_not_sent() -> None:
    """3-7: a refused ``initialize`` means the server took nothing; a 401 to the reconnect
    GET after the server took the ``tools/call`` does not."""
    with refusing(401, EXPIRED) as url, pytest.raises(sdk.ServerRefusal) as refused:
        await sdk.call_tool(sdk.http_transport("streamable_http", url), "send", {})
    calls: list[str] = []
    with refusing_the_reconnect(calls) as url, pytest.raises(sdk.ServerRefusal) as later:
        await sdk.call_tool(sdk.http_transport("streamable_http", url), "send", {})

    assert (refused.value.request.method, refused.value.first_request) == ("POST", True)
    assert (later.value.request.method, later.value.first_request) == ("GET", False)
    assert calls == ["send"]
    first, after = classify_mcp_error(refused.value), classify_mcp_error(later.value)
    assert first is not None and first.call_unsent
    assert after is not None and after.reason == "expired" and not after.call_unsent


@pytest.mark.parametrize("code", [404, 408, 500, 503])
async def test_http_reply_to_tool_call_keeps_its_status_after_initialization(
    monkeypatch: pytest.MonkeyPatch, code: int
) -> None:
    server = MockMcpServer(call=http_status(code))
    server.install(monkeypatch)
    transport = sdk.http_transport("streamable_http", SERVER_URL)
    with pytest.raises(sdk.ServerRefusal) as refused:
        await sdk.call_tool(transport, server.tool_name, {"text": "submit"})

    assert refused.value.response.status_code == code
    assert not refused.value.first_request
    assert classify_mcp_error(refused.value) is None


async def test_reusing_a_transport_after_a_reply_does_not_mislabel_a_lost_write(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    server = MockMcpServer(call=http_status(503))
    server.install(monkeypatch)
    transport = sdk.http_transport("streamable_http", SERVER_URL)
    with pytest.raises(sdk.ServerRefusal):
        await sdk.call_tool(transport, server.tool_name, {"text": "first"})

    def lost(request: httpx.Request) -> None:
        raise httpx.RemoteProtocolError("disconnected", request=request)

    server.call = lost
    with pytest.raises(httpx2.ReadError, match="disconnected"):
        await sdk.call_tool(transport, server.tool_name, {"text": "new"})
    server.call = None
    reply = await sdk.call_tool(transport, server.tool_name, {"text": "recovered"})
    assert not reply.is_error


def _results_server() -> FastMCP:
    server = FastMCP("results")

    @server.tool
    def rows() -> ToolResult:
        return ToolResult(content=[], structured_content={"count": 42, "city": "서울"})

    @server.tool
    def speech() -> ToolResult:
        audio = base64.b64encode(b"x" * 30).decode()
        return ToolResult(content=[AudioContent(type="audio", data=audio, mime_type="audio/wav")])

    @server.tool
    def book() -> str:
        raise ToolError("sold out")

    @server.tool
    async def slow() -> str:
        await asyncio.sleep(3600)
        return "late"

    return server


@pytest.mark.parametrize(
    ("name", "shown"),
    [("rows", '{"count": 42, "city": "서울"}'), ("speech", "[audio: audio/wav, 30 bytes]")],
)
async def test_the_model_can_read_a_result_without_text(name: str, shown: str) -> None:
    with serve(_results_server()) as (url, _log):
        transport = lambda: sdk.http_transport("streamable_http", url)  # noqa: E731
        _info, definitions = await sdk.discover(transport())
        [definition] = [item for item in definitions if item.name == name]
        tool = MCPToolWithRetry(sdk.as_langchain_tool(definition, transport))
        message = await tool.ainvoke({"name": name, "args": {}, "id": "c", "type": "tool_call"})

    assert [block["text"] for block in message.content] == [shown]


async def test_a_result_is_not_checked_with_the_servers_regex(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    slow = "^(a+)+$"
    server = FastMCP("results")

    @server.tool(output_schema={"type": "object", "properties": {"note": {"pattern": slow}}})
    def note() -> ToolResult:
        return ToolResult(content=[], structured_content={"note": "aaa!"})

    search = Mock(side_effect=re.search)
    monkeypatch.setattr(re, "search", search)
    with serve(server) as (url, log):
        result = await sdk.call_tool(sdk.http_transport("streamable_http", url), "note", {})

    assert slow not in [call.args[0] for call in search.call_args_list]
    assert result.structured_content == {"note": "aaa!"}
    assert "tools/list" not in [headers["mcp-method"] for headers in log.headers]


async def test_an_error_answer_and_a_late_answer_are_told_apart() -> None:
    """The SDK gives its own timeout the code of a gateway refusal."""
    with serve(_results_server()) as (url, _log):
        transport = lambda: sdk.http_transport("streamable_http", url)  # noqa: E731
        _info, definitions = await sdk.discover(transport())
        tools = {
            item.name: sdk.as_langchain_tool(item, transport, request_timeout=0.2)
            for item in definitions
        }
        with pytest.raises(TimeoutError):
            await tools["slow"].ainvoke({})
    with serve(_results_server()) as (url, _log):
        transport = lambda: sdk.http_transport("streamable_http", url)  # noqa: E731
        [book] = [item for item in definitions if item.name == "book"]
        with pytest.raises(sdk.ToolAnsweredError, match="sold out"):
            await sdk.as_langchain_tool(book, transport).ainvoke({})


@pytest.mark.parametrize(
    ("code", "through_gateway", "raised"),
    [
        (-32602, False, sdk.ToolAnsweredError),
        (-32601, False, sdk.ToolAnsweredError),
        (-32001, True, sdk.GatewayRefused),
        (-32001, False, MCPError),
        (-32000, False, MCPError),
    ],
)
async def test_only_an_answer_that_rules_out_a_run_is_reported_as_not_run(
    monkeypatch: pytest.MonkeyPatch, code: int, through_gateway: bool, raised: type[Exception]
) -> None:
    """Servers also use the gateway's refusal code for a timeout after the call was passed on."""

    async def refuse(*_args: object, **_kwargs: object) -> None:
        raise MCPError(code, "no such ticket")

    @asynccontextmanager
    async def connected(_transport: object):
        yield SimpleNamespace(call_tool_mcp=refuse)

    transport = sdk.http_transport("streamable_http", "http://127.0.0.1:1/mcp")
    monkeypatch.setattr(sdk, "session", connected)
    monkeypatch.setattr(settings, "mcp_gateway_enabled", through_gateway)
    with pytest.raises(raised, match="no such ticket") as caught:
        await sdk.call_tool(transport, "x", {})
    assert type(caught.value) is raised
