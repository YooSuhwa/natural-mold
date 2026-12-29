"""Bind approved MCP tools once per lease, with stable opaque IDs and per-server auth."""

from __future__ import annotations

from typing import TYPE_CHECKING

from app.agent_runtime.runtime_hydration_guard import assert_pre_marker

if TYPE_CHECKING:
    from app.tool_gateway.executors.mcp import BoundMcpTool


async def load_selected_mcp_tools_strict(mcp_configs: list[dict]) -> list[BoundMcpTool]:
    from app.tool_gateway.executors.mcp import selected_tools

    assert_pre_marker("load_selected_mcp_tools_strict")
    return selected_tools(mcp_configs, leased=True)
