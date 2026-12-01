"""Strict pre-marker MCP loading (parent Task 10, internal I13).

Unlike the cached legacy loader this performs exactly one uncached discovery
per selected server and never substitutes stub tools. Auth injection is
scoped per server (two servers exposing the same tool name never see each
other's injected arguments), wrapped tools send each call exactly once (no
retry re-send under a single dispatch permit), and every reason/descriptor
uses an opaque server id so URL-embedded secrets never reach errors, digests
or model-visible tool names.

Retained tools hold only their connection config: each permitted call opens a
fresh session (``tools/call`` only, never ``list_tools``), so no discovery
happens after the marker.
"""

from __future__ import annotations

import hashlib
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any

from langchain_core.tools import BaseTool

from app.agent_runtime import mcp_tool_loader
from app.agent_runtime.mcp_tool_loader import (
    _McpPlan,
    _plan_mcp_servers,
    _wrap_selected_tool,
    server_inject,
)
from app.agent_runtime.runtime_hydration_guard import assert_pre_marker

# (server key, server config, argument auth by tool name) -> adapted tools
DiscoverTools = Callable[
    [str, dict[str, Any], dict[str, dict[str, Any]]], Awaitable[list[BaseTool]]
]


class McpStrictLoadError(RuntimeError):
    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


@dataclass(frozen=True, slots=True)
class StrictMcpTool:
    tool: BaseTool
    server_id: str
    mcp_tool_name: str
    config: dict[str, Any]
    headers: dict[str, Any]
    auth: dict[str, Any]


def opaque_server_id(identity: str) -> str:
    return "srv_" + hashlib.sha256(identity.encode()).hexdigest()[:16]


def _lease_server_ids(plan: _McpPlan) -> dict[str, str]:
    """Each planned server's lease id, by plan key.

    The id names renamed tools (``srv_<id>_<tool>``), descriptors and failure reasons, and a
    HiTL resume prepares a new lease that must give the tools the names the checkpoint holds.
    So it comes from the server's id when every tool of the planned server names that one
    server and no other planned server of the run does: the plan key holds master-key HMACs
    of the URL credentials and the headers, so it changes with a credential, a master-key
    rotation, and between processes that disagree on the active key in a rolling restart.
    The others keep the plan key: configs without a server id, a connection two servers
    share, and a server split over two connections (its credential changed between two of
    the run's links). The tags keep the two kinds apart, so planned servers of one run never
    share an id.
    """
    alone: dict[str, list[str]] = {}  # server id -> the planned servers made of it alone
    for key in plan.servers:
        ids = {
            str(tc.get("mcp_server_id") or "")
            for (k, _), tc in plan.tool_configs.items()
            if k == key
        }
        if len(ids) == 1 and "" not in ids:
            alone.setdefault(ids.pop(), []).append(key)
    lease_ids = {key: opaque_server_id(f"plan_key\0{key}") for key in plan.servers}
    for server_id, keys in alone.items():
        if len(keys) == 1:
            lease_ids[keys[0]] = opaque_server_id(f"server_id\0{server_id}")
    return lease_ids


async def default_discover(
    key: str, server_config: dict[str, Any], inject: dict[str, dict[str, Any]]
) -> list[BaseTool]:
    """One transient session lists the tools; each later call opens its own session."""
    from app.config import settings

    return await mcp_tool_loader.load_server_tools(
        server_config, inject, float(settings.mcp_connection_timeout)
    )


def _disambiguate(loaded: list[StrictMcpTool]) -> None:
    counts: dict[str, int] = {}
    for item in loaded:
        counts[item.tool.name] = counts.get(item.tool.name, 0) + 1
    for item in loaded:
        if counts[item.tool.name] > 1:
            item.tool.name = f"{item.server_id}_{item.mcp_tool_name}"


async def load_selected_mcp_tools_strict(
    mcp_configs: list[dict], *, discover: DiscoverTools, call_timeout_seconds: float
) -> list[StrictMcpTool]:
    """Any discovery/cleanup failure or missing/hidden selected tool raises."""

    assert_pre_marker("load_selected_mcp_tools_strict")
    plan = _plan_mcp_servers(mcp_configs)
    lease_ids = _lease_server_ids(plan)
    loaded: list[StrictMcpTool] = []
    for key, config in plan.servers.items():
        server_id = lease_ids[key]
        server_auth = plan.server_tool_auth.get(key, {})
        auth_keys = {name for auth in server_auth.values() for name in auth}
        try:
            server_tools = await discover(key, config, server_inject(plan, key))
        except Exception as error:  # noqa: BLE001 - every failure aborts preparation
            raise McpStrictLoadError(f"discovery:{server_id}") from error
        found = {t.name: t for t in server_tools if t.name in plan.tool_filter[key]}
        if set(found) != plan.tool_filter[key]:
            raise McpStrictLoadError(f"selected_tool_missing:{server_id}")
        for name in sorted(found):
            wrapped = _wrap_selected_tool(
                found[name],
                key,
                config,
                plan,
                call_timeout_seconds,
                auth_keys=auth_keys,
                max_retries=1,
            )
            if wrapped is None:
                raise McpStrictLoadError(f"selected_tool_hidden:{server_id}")
            loaded.append(
                StrictMcpTool(
                    tool=wrapped,
                    server_id=server_id,
                    mcp_tool_name=name,
                    config=plan.tool_configs[(key, name)],
                    headers=dict(config.get("headers") or {}),
                    auth=dict(server_auth.get(name) or {}),
                )
            )
    _disambiguate(loaded)
    return loaded
