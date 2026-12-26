"""Build a lease's MCP descriptors from the approved catalog before its marker."""

from __future__ import annotations

from app.agent_runtime.mcp_strict_loader import load_selected_mcp_tools_strict
from app.agent_runtime.prepared_mcp_resources import PreparedMcpResources, freeze_tool
from app.agent_runtime.run_error_codes import SERVICE_TIMEOUT

PREPARATION_FAILED = "mcp_preparation_failed"


class McpPreparationError(RuntimeError):
    def __init__(self, reason: str) -> None:
        super().__init__(f"{PREPARATION_FAILED}:{reason}")
        self.reason = reason
        self.code = SERVICE_TIMEOUT if reason == "timeout" else PREPARATION_FAILED


async def prepare_mcp_tools(mcp_configs: list[dict]) -> PreparedMcpResources:
    if any(
        not config.get("mcp_tool_id") or not isinstance(config.get("mcp_approved_definition"), dict)
        for config in mcp_configs
    ):
        raise McpPreparationError("selected_tool_missing")
    try:
        loaded = await load_selected_mcp_tools_strict(mcp_configs)
        tools = tuple(freeze_tool(item) for item in loaded)
    except Exception as error:
        raise McpPreparationError(f"internal:{type(error).__name__}") from error
    return PreparedMcpResources(tools=tools, discovery_count=0)
