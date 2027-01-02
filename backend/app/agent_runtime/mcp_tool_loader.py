from __future__ import annotations

import logging
from collections.abc import Callable, Iterable, Mapping, Sequence
from typing import TYPE_CHECKING, Any

from langchain_core.tools import BaseTool

from app.agent_runtime.runtime_hydration_guard import assert_pre_marker
from app.tool_gateway.executors.mcp_connection import SUBSTITUTE_CONFIG
from app.tool_gateway.registry import runtime_name
from app.tools.keys import ref_from_config
from app.tools.risk import ToolRiskLevel, risk_from_tool_config

if TYPE_CHECKING:
    from app.guardrails.tool_risk import ToolRiskPolicy

logger = logging.getLogger(__name__)


def connection_requirement(tool: BaseTool) -> Mapping[str, Any] | None:
    from app.tool_gateway.langchain import GatewayTool

    return tool.descriptor.connection_requirement if isinstance(tool, GatewayTool) else None


def substitute_configs(
    items: list[dict[str, Any]], *, company: ToolRiskPolicy | None = None
) -> list[dict[str, Any]]:
    """The MCP config entries of the connection substitutes ``items`` offer (3-4), less
    those the run's ``company`` policy hides: it judges each by the ref the tool has when
    connected and the risk level the offer kept (an MCP tool's level when the offer kept
    none), as it judges the connected tool, and the substitute itself by its name
    (``hides_stand_in``), as ``apply_to_agent`` will."""
    from app.credentials.connection_requirements import (
        SUBSTITUTE_KEY,
        substitute_tools,
        without_substitute,
    )
    from app.guardrails.tool_risk import hides_stand_in

    configs: list[dict[str, Any]] = []
    for item in items:
        offer = item.get(SUBSTITUTE_KEY) or {}
        [requirement] = without_substitute([item])
        for tool in substitute_tools(item):
            approved = tool.get("mcp_approved_definition")
            schema = approved.get("input_schema") if isinstance(approved, dict) else None
            if not isinstance(schema, dict) or not schema:
                continue
            config = {
                "mcp_server_id": str((item.get("resource") or {}).get("id")),
                "mcp_server_name": str(offer.get("mcp_server_name") or ""),
                "mcp_tool_id": tool.get("mcp_tool_id"),
                **({k: tool[k] for k in ("call_name", "call_aliases") if k in tool}),
                "mcp_tool_name": str(tool["mcp_tool_name"]),
                "mcp_approved_definition": approved,
                **({k: tool[k] for k in ("pinned", "search_text") if k in tool}),
                SUBSTITUTE_CONFIG: requirement,
            }
            if company is not None and hides_stand_in(
                company,
                ref_from_config(
                    {"definition_key": "mcp", **config},
                    name=runtime_name(config),
                ),
                _offered_level(tool.get("mcp_risk_level")),
            ):
                continue
            configs.append(config)
    return configs


def builtin_substitute_configs(
    items: Iterable[Mapping[str, Any]], *, company: ToolRiskPolicy | None = None
) -> list[dict[str, Any]]:
    """The configs of the substitutes ``items`` offer for tools of Moldy's own, less those the
    run's ``company`` policy hides, as ``substitute_configs`` does for MCP tools."""
    from app.credentials.connection_requirements import builtin_substitute, without_substitute

    configs: list[dict[str, Any]] = []
    for item in items:
        config = builtin_substitute(item)
        if config is None or hidden_builtin(config, company):
            continue
        [requirement] = without_substitute([item])
        configs.append({**config, SUBSTITUTE_CONFIG: requirement})
    return configs


def built_substitutes(
    configs: Iterable[dict[str, Any]], create: Callable[[dict[str, Any]], BaseTool | None]
) -> list[BaseTool]:
    """The tools of ``builtin_substitute_configs`` that only ask for a connection."""
    tools = [tool for config in configs if (tool := create(config)) is not None]
    return [tool for tool in tools if connection_requirement(tool) is not None]


def hidden_builtin(config: dict[str, Any], company: ToolRiskPolicy | None) -> bool:
    from app.guardrails.tool_risk import hides_stand_in

    ref = ref_from_config(config, name=runtime_name(config))
    return company is not None and hides_stand_in(
        company, ref, risk_from_tool_config(config).risk_level
    )


def substitute_taken_names(tools_config: Iterable[Mapping[str, Any]]) -> frozenset[str]:
    """The names no connection substitute is offered under (3-4): those of the run's own
    tools other than MCP ones (the registry keeps MCP names of two servers apart) and
    those Deep Agents and the runtime give their tools (``STORED_RESERVED_TOOL_NAMES``). A
    substitute with one of them would take that tool's place, or a stored runtime policy
    would drop it after the notice left its tool out, so the notice keeps the tool."""
    from app.agent_runtime.runtime_policy_capabilities import STORED_RESERVED_TOOL_NAMES

    own = {runtime_name(config) for config in tools_config if not config.get("mcp_server_url")}
    return frozenset(own) | STORED_RESERVED_TOOL_NAMES


def free_substitutes(substitutes: Sequence[BaseTool], tools: Sequence[BaseTool]) -> list[BaseTool]:
    """``substitutes`` whose names neither a tool in ``tools`` (the run's others) nor one
    Deep Agents adds has: a substitute never takes another tool's place (3-4). The offer
    already left out the names ``substitute_taken_names`` knows, so one left out here is a
    name only the runtime's own tools have, and its notice no longer lists the tool."""
    from app.agent_runtime.runtime_policy_capabilities import STORED_RESERVED_TOOL_NAMES

    taken = {tool.name for tool in tools} | STORED_RESERVED_TOOL_NAMES
    free = [tool for tool in substitutes if tool.name not in taken]
    if len(free) < len(substitutes):
        logger.warning(
            "connection substitutes left out: another tool has the name %s",
            sorted(tool.name for tool in substitutes if tool.name in taken),
        )
    return free


def _offered_level(raw: Any) -> ToolRiskLevel:
    try:
        return ToolRiskLevel(str(raw))
    except ValueError:
        return ToolRiskLevel.EXTERNAL_MUTATION


def planned_mcp_tools(mcp_configs: list[dict]) -> list[BaseTool]:
    """Preview and runtime bind the same approved catalog without contacting a server."""
    from app.tool_gateway.executors.mcp import selected_tools

    return [item.tool for item in selected_tools(mcp_configs, leased=False)]


async def _build_mcp_tools(mcp_configs: list[dict]) -> list[BaseTool]:
    assert_pre_marker("_build_mcp_tools")
    return planned_mcp_tools(mcp_configs)
