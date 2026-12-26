"""Strict MCP loading: per-server auth, single send, opaque ids, typed failures."""

from __future__ import annotations

from typing import Any

import pytest

from app.agent_runtime.mcp_preparation import McpPreparationError, prepare_mcp_tools
from app.tools.keys import ref_of

PATH_SECRET = "sk-path-secret-123"


def _config(name: str, url: str, token: str) -> dict[str, Any]:
    from uuid import uuid4

    from tests.authz.f12_mock_mcp import mcp_config

    return mcp_config(
        name=name,
        mcp_tool_name=name,
        mcp_server_id=str(uuid4()),
        mcp_server_url=url,
        mcp_tool_id=str(uuid4()),
        mcp_transport_headers={"X-Tenant": url},
        auth_config={"api_token": token},
        credential_destination=None,
        credentials=None,
        mcp_approved_definition={
            "description": name,
            "input_schema": {
                "type": "object",
                "properties": {"api_token": {"type": "string"}},
                "required": ["api_token"],
            },
        },
    )


@pytest.fixture(autouse=True)
def server(monkeypatch: pytest.MonkeyPatch) -> None:
    from tests.authz.f12_mock_mcp import MockMcpServer

    MockMcpServer().install(monkeypatch)


async def test_auth_injection_is_scoped_per_server_and_names_are_opaque(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from app.mcp import sdk
    from app.tool_gateway.langchain import GatewayTool

    dispatched: dict[str, dict[str, Any]] = {}

    async def send(transport: Any, name: str, arguments: dict[str, Any], **kwargs: Any):
        assert name == "search"
        dispatched[transport.url] = arguments
        return sdk.CallResult([], {"ok": True}, None, False)

    monkeypatch.setattr(sdk, "call_tool", send)
    configs = [
        _config("search", "https://a.test/mcp", "token-a"),
        _config("search", f"https://b.test/mcp/{PATH_SECRET}", "token-b"),
    ]
    prepared = await prepare_mcp_tools(configs)
    assert not dispatched
    names = sorted(item.tool_name for item in prepared.tools)
    assert len(set(names)) == 2 and all(n.startswith("srv_") for n in names)
    refs = sorted((ref_of(item.tool).key, ref_of(item.tool).name) for item in prepared.tools)
    assert refs == sorted((f"mcp:{config['mcp_tool_id']}", "search") for config in configs)
    assert {item.mcp_tool_name for item in prepared.tools} == {"search"}
    assert PATH_SECRET not in repr([item.digest_fields() for item in prepared.tools])
    assert len({item.header_digest for item in prepared.tools}) == 2
    for item in prepared.tools:
        assert isinstance(item.tool, GatewayTool) and "api_token" not in item.tool.args
        await item.tool.ainvoke({})
    assert dispatched == {config["mcp_server_url"]: config["auth_config"] for config in configs}


async def test_failed_call_is_sent_exactly_once(monkeypatch: pytest.MonkeyPatch) -> None:
    from app.mcp import sdk

    calls: list[str] = []

    async def fail(_transport: Any, name: str, *args: Any, **kwargs: Any) -> None:
        calls.append(name)
        raise ConnectionError("transport dropped")

    monkeypatch.setattr(sdk, "call_tool", fail)
    prepared = await prepare_mcp_tools([_config("write", "https://a.test/mcp", "t")])
    result = await prepared.tools[0].tool.ainvoke({})
    assert calls == ["write"]
    assert "[MCP Tool Error]" in str(result)


async def test_url_secret_never_reaches_the_log_or_the_unavailable_tool(
    caplog: pytest.LogCaptureFixture, monkeypatch: pytest.MonkeyPatch
) -> None:
    from app.mcp import sdk

    def fail(*args: Any, **kwargs: Any) -> None:
        raise ConnectionError(f"refused {PATH_SECRET}")

    monkeypatch.setattr(sdk, "session", fail)
    config = _config("search", f"https://b.test/mcp/{PATH_SECRET}", "t")
    prepared = await prepare_mcp_tools([config])
    [item] = prepared.tools
    result = await item.tool.ainvoke({})
    assert "temporarily unavailable" in result
    assert PATH_SECRET not in caplog.text + result + item.tool.description + repr(prepared)


async def test_malformed_config_is_a_typed_preparation_failure() -> None:
    with pytest.raises(McpPreparationError) as error:
        await prepare_mcp_tools([{"name": "search"}])
    assert error.value.code == "mcp_preparation_failed"
    assert error.value.reason == "selected_tool_missing"
