"""No MCP session is opened while the materialization transaction holds locks."""

from __future__ import annotations

from typing import Any

import pytest

from app.agent_runtime.mcp_preparation import prepare_mcp_tools
from app.mcp import sdk
from tests.authz.prepared_materialization_testkit import mcp_config


@pytest.mark.parametrize("seconds", [1, 300])
async def test_server_timeouts_are_not_spent_inside_preparation(
    monkeypatch: pytest.MonkeyPatch, seconds: int
) -> None:
    def unexpected(*args: Any, **kwargs: Any) -> None:
        pytest.fail("MCP 서버가 대화 준비를 지연시킬 수 있습니다.")

    monkeypatch.setattr(sdk, "session", unexpected)
    monkeypatch.setattr(sdk, "discover", unexpected)
    configs = [
        {
            **mcp_config(name),
            "mcp_server_url": f"https://{name}.test",
            "mcp_call_timeout_seconds": seconds,
        }
        for name in ("primary", "secondary")
    ]
    prepared = await prepare_mcp_tools(configs)
    assert {item.tool_name for item in prepared.tools} == {"primary", "secondary"}
    assert prepared.discovery_count == 0
