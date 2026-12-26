"""Bounded MCP preparation before the materialization marker (parent Task 10, I13).

Called by prepared-run materialization while the canonical gateway locks and
transaction are held. Exactly one uncached discovery per selected server runs, all of
them at once, each within the smaller of the per-server and the total limit. A server
that fails or stays silent leaves its tools unavailable for the run; a selected tool that
an answering server lacks or hides aborts with a typed ``mcp_preparation_failed``.
Transient discovery sessions are closed before this returns. The retained tools keep only
their connection config: each later call opens a fresh session under a dispatch permit and
is bounded by its server's call limit (independent of the discovery budget). No
discovery may happen after the marker.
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
