"""Pre-marker MCP preparation uses approved definitions, never remote discovery."""

from __future__ import annotations

from typing import Any

import pytest

from app.agent_runtime.mcp_preparation import McpPreparationError, prepare_mcp_tools
from app.agent_runtime.mcp_strict_loader import load_selected_mcp_tools_strict

SECRET = "Bearer mcp-secret-token"


def _config(name: str, url: str = "https://mcp.test/a") -> dict[str, Any]:
    return {
        "name": name,
        "mcp_tool_name": name,
        "mcp_tool_id": f"tool-{name}",
        "mcp_approved_definition": {"description": name, "input_schema": {"type": "object"}},
        "mcp_server_url": url,
        "mcp_transport_headers": {"Authorization": SECRET},
        "connection_id": "conn-1",
    }


@pytest.fixture(autouse=True)
def no_session(monkeypatch: pytest.MonkeyPatch) -> None:
    from app.mcp import sdk

    def unexpected(*args: Any, **kwargs: Any) -> None:
        pytest.fail("준비 단계에서 원격 서버를 열었습니다.")

    monkeypatch.setattr(sdk, "http_transport", unexpected)
    monkeypatch.setattr(sdk, "discover", unexpected)


@pytest.mark.asyncio
async def test_selected_fake_mcp_tool_is_completely_resolved() -> None:
    configs = [_config("search"), _config("fetch")]
    prepared = await prepare_mcp_tools(configs)
    again = await prepare_mcp_tools(configs)

    assert prepared.discovery_count == again.discovery_count == 0
    assert sorted(item.mcp_tool_name for item in prepared.tools) == ["fetch", "search"]
    assert all(item.secret_reference_ids == ("conn-1",) for item in prepared.tools)
    assert prepared.digest == again.digest
    assert SECRET not in repr(prepared) and SECRET not in prepared.digest
    assert prepared.descriptor_ids == {item.descriptor_id for item in prepared.tools}


async def test_selected_lease_repr_omits_transport_headers() -> None:
    [selected] = await load_selected_mcp_tools_strict([_config("search")])

    assert selected.headers["Authorization"] == SECRET
    assert SECRET not in repr(selected)


@pytest.mark.asyncio
async def test_missing_selected_tool_aborts_without_stub() -> None:
    absent = {**_config("absent"), "mcp_approved_definition": None}
    with pytest.raises(McpPreparationError) as error:
        await prepare_mcp_tools([_config("search"), absent])

    assert error.value.code == "mcp_preparation_failed"
    assert error.value.reason == "selected_tool_missing"


@pytest.mark.parametrize("transport", ["streamable_http", "sse"])
async def test_approved_tool_can_be_prepared_even_if_server_is_offline(transport: str) -> None:
    config = {**_config("search"), "mcp_server_transport": transport}
    prepared = await prepare_mcp_tools([config])
    [item] = prepared.tools
    assert item.mcp_tool_name == "search"
    assert item.tool.description == "search"
    assert prepared.discovery_count == 0


async def test_each_server_has_its_own_descriptor_without_discovery() -> None:
    configs = [_config("search", "https://mcp.test/a"), _config("search2", "https://mcp.test/b")]
    prepared = await prepare_mcp_tools(configs)
    assert {item.tool.name for item in prepared.tools} == {"search", "search2"}
    assert len({item.server_key for item in prepared.tools}) == 2
    assert prepared.discovery_count == 0
