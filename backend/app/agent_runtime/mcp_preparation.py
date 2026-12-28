"""Build a lease's MCP descriptors from the approved catalog before its marker.

The discovery fallback limits concurrent server connections independently of call timeouts.
"""

from __future__ import annotations

import anyio

from app.agent_runtime.mcp_strict_loader import (
    DiscoverTools,
    McpStrictLoadError,
    default_discover,
    load_selected_mcp_tools_strict,
)
from app.agent_runtime.prepared_mcp_resources import PreparedMcpResources, freeze_tool
from app.agent_runtime.run_error_codes import SERVICE_TIMEOUT

PREPARATION_FAILED = "mcp_preparation_failed"


class McpPreparationError(RuntimeError):
    def __init__(self, reason: str) -> None:
        super().__init__(f"{PREPARATION_FAILED}:{reason}")
        self.reason = reason
        self.code = SERVICE_TIMEOUT if reason == "timeout" else PREPARATION_FAILED


async def prepare_mcp_tools(
    mcp_configs: list[dict],
    *,
    per_server_timeout: float,
    total_timeout: float,
    discover: DiscoverTools = default_discover,
) -> PreparedMcpResources:
    if not mcp_configs:
        return PreparedMcpResources(tools=(), discovery_count=0)
    count = 0

    async def bounded(key: str, config: dict, inject: dict) -> list:
        nonlocal count
        count += 1
        with anyio.fail_after(min(per_server_timeout, total_timeout)):
            return await discover(key, config, inject)

    try:
        loaded = await load_selected_mcp_tools_strict(
            mcp_configs,
            discover=bounded,
        )
        tools = tuple(freeze_tool(item) for item in loaded)
    except McpStrictLoadError as error:
        raise McpPreparationError(error.reason) from error
    except Exception as error:
        raise McpPreparationError(f"internal:{type(error).__name__}") from error
    return PreparedMcpResources(tools=tools, discovery_count=count)
