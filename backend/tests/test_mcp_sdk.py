"""``app.mcp.sdk`` against a real MCP server over HTTP (tests/mcp_http_fixture.py)."""

from __future__ import annotations

import httpx
import pytest
from fastmcp import FastMCP

from app.agent_runtime.mcp_auth_errors import classify_mcp_error
from app.agent_runtime.mcp_cache import _unwrap_mcp_result_artifact
from app.mcp import sdk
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
