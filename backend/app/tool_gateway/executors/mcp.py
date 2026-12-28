from __future__ import annotations

from collections import Counter
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass, field
from typing import Any
from uuid import uuid4

from langchain_core.tools import BaseTool, StructuredTool

from app.agent_runtime.mcp_app_runtime import mcp_app_context, record_mcp_app_binding
from app.agent_runtime.mcp_auth_context import McpAuthContext
from app.agent_runtime.mcp_destination import mcp_destination_error
from app.agent_runtime.mcp_strict_loader import StrictMcpTool
from app.agent_runtime.mcp_tool_loader import (
    SUBSTITUTE_CONFIG,
    ConnectionSubstituteTool,
    _origin,
    _qualified_name,
    _server_key,
)
from app.config import settings
from app.mcp import decisions, review, sdk
from app.mcp import gateway as relay
from app.mcp.apps import normalize_tool_ui_meta, tool_allows_visibility
from app.tool_gateway.contracts import (
    ExecutorKind,
    PreparedCall,
    ToolCallContext,
    ToolDescriptor,
    ToolResult,
)
from app.tool_gateway.executors.mcp_connection import connection_for, server_scope, server_transport
from app.tool_gateway.executors.mcp_target import McpTarget, destination_fingerprint
from app.tool_gateway.executors.mcp_transport import MCPToolWithRetry
from app.tool_gateway.gateway import Gateway
from app.tool_gateway.langchain import GatewayTool
from app.tool_gateway.names import opaque_server_id
from app.tool_gateway.registry import model_description, stored_aliases, stored_name
from app.tool_gateway.results import refused
from app.tools.keys import attach_tool_ref, ref_from_config
from app.tools.risk import ToolRiskLevel, mcp_tool_risk

AppWire = Callable[..., Awaitable[dict[str, Any]]]


@dataclass(frozen=True, slots=True)
class McpExecutor:
    kind: ExecutorKind = field(default="mcp", init=False)
    descriptor: ToolDescriptor
    target: McpTarget | None
    transport: MCPToolWithRetry = field(repr=False)
    connection: dict[str, Any] = field(repr=False)
    decision: decisions.DecisionContext | None
    blocked: str | None = None

    async def describe(self, ctx: ToolCallContext) -> Sequence[ToolDescriptor]:
        return (self.descriptor,)

    async def preflight_refusal(
        self, ctx: ToolCallContext, call: PreparedCall
    ) -> ToolResult | None:
        reason = self.blocked
        if not reason and (
            self.target is None
            or not self.target.matches(ctx)
            or not await self.target.available(self.descriptor)
        ):
            reason = "definition_changed"
        if reason:
            await decisions.record(
                self.decision,
                outcome="denied",
                reason_code=reason,
                arguments=call.arguments,
                attempts=0,
                run_id=ctx.run_id,
            )
            return refused(reason)
        return None

    async def invoke(
        self, ctx: ToolCallContext, call: PreparedCall, account: Any, *, deadline: float
    ) -> ToolResult:
        if refusal := await self.preflight_refusal(ctx, call):
            return refusal
        result = await self.transport.dispatch(ctx, call, deadline=deadline)
        if result.reason == "mcp_tool_missing" and self.target is not None:
            await self.target.refresh(self.descriptor, self.connection)
        return result


def _definition(config: dict[str, Any]) -> review.Definition | None:
    stored = config.get("mcp_approved_definition")
    if not isinstance(stored, dict):
        return None
    return review.Definition.from_descriptor(stored)


def _app_transport(
    connection: dict[str, Any], definition: sdk.ToolDefinition, wire: AppWire, timeout: float
) -> BaseTool:
    async def invoke(**arguments: Any) -> dict[str, Any]:
        response = await wire(
            transport=connection["transport"],
            url=connection["url"],
            headers=connection["headers"],
            scope=server_scope(connection),
            credentialed=connection["credentialed"],
            tool_name=definition.name,
            arguments=arguments,
            request_timeout=timeout,
            raise_errors=True,
        )
        if not response.get("success"):
            raise sdk.ToolAnsweredError("MCP App tool call failed")
        return response

    return StructuredTool(
        name=definition.name,
        description=definition.description,
        args_schema=definition.input_schema,
        coroutine=invoke,
    )


def _bound_gateway(
    config: dict[str, Any],
    definition: review.Definition,
    name: str,
    *,
    app_wire: AppWire | None = None,
) -> tuple[Gateway, ToolDescriptor, dict[str, Any]]:
    source = str(config["mcp_tool_name"])
    server_url = config["mcp_server_url"]
    timeout = float(config.get("mcp_call_timeout_seconds") or settings.mcp_call_timeout)
    tool_meta = normalize_tool_ui_meta(definition.metadata)
    spec = sdk.ToolDefinition(
        source,
        definition.description,
        definition.input_schema,
        definition.annotations,
        tool_meta,
    )
    connection = connection_for(config, tools=[source])
    inner = (
        _app_transport(connection, spec, app_wire, timeout)
        if app_wire is not None
        else sdk.as_langchain_tool(
            spec,
            lambda: server_transport(connection),
            inject=config.get("auth_config"),
            request_timeout=timeout,
        )
    )
    risk = mcp_tool_risk(
        source,
        metadata=definition.annotations,
        config={**config, "description": definition.description},
    )
    descriptor = ToolDescriptor(
        resource_key=f"mcp:{config['mcp_tool_id']}",
        executor="mcp",
        call_name=name,
        aliases=stored_aliases(config),
        source_name=source,
        description=model_description(config, definition.description),
        input_schema=inner.args_schema if isinstance(inner.args_schema, dict) else {},
        definition_fingerprint=review.fingerprint(source, definition, server_url),
        destination_fingerprint=destination_fingerprint(connection["transport"], server_url),
        risk=risk,
        account_kind=(
            "per_user"
            if config.get("credential_mode") == "per_user"
            else "shared"
            if config.get("credential_id")
            else "none"
        ),
    )
    decision = decisions.DecisionContext.from_config(
        config, risk_level=risk.risk_level.value, gateway=relay.enabled()
    )
    app_context = mcp_app_context(config, tool_meta) if app_wire is None else None
    transport = MCPToolWithRetry(
        inner,
        max_retries=1,
        read_only=risk.risk_level == ToolRiskLevel.READ_ONLY,
        timeout_seconds=timeout,
        mcp_app_context=app_context,
        binding_recorder=record_mcp_app_binding if app_context else None,
        auth_context=McpAuthContext.from_config(config),
        decision_context=decision,
    )
    transport.name = name
    executor = McpExecutor(
        descriptor,
        McpTarget.from_config(config),
        transport,
        connection,
        decision,
        "credential_destination" if mcp_destination_error(config) else None,
    )
    metadata = {
        **(spec.langchain_metadata() or {}),
        "server_name": str(config.get("mcp_server_name") or ""),
    }
    return Gateway(executor, timeout_seconds=timeout), descriptor, metadata


def _accepted(config: dict[str, Any]) -> bool:
    return bool(
        config.get("mcp_tool_id")
        and config.get("mcp_tool_name")
        and config.get("mcp_server_url")
        and config.get("mcp_server_transport", "streamable_http") in {"sse", "streamable_http"}
        and config.get("mcp_approved_definition") is not None
    )


def selected_tools(configs: Sequence[dict[str, Any]], *, leased: bool) -> list[StrictMcpTool]:
    selected = [config for config in configs if _accepted(config) or config.get(SUBSTITUTE_CONFIG)]
    names = [stored_name(config) or str(config["mcp_tool_name"]) for config in selected]
    counts = Counter(names)
    loaded: list[StrictMcpTool] = []
    for config, name in zip(selected, names, strict=True):
        source = str(config["mcp_tool_name"])
        substitute = bool(config.get(SUBSTITUTE_CONFIG))
        server = str(config.get("mcp_server_id") or "")
        key = _server_key(config) if not server and not substitute else ""
        server_id = opaque_server_id(f"server_id\0{server}" if server else f"plan_key\0{key}")
        if counts[name] > 1 and not stored_name(config):
            name = (
                f"{server_id}_{source}" if leased else _qualified_name(_origin(config, key), source)
            )
        tool: BaseTool
        headers: dict[str, Any] = {}
        if substitute:
            tool = ConnectionSubstituteTool.from_config(config)
            tool.name = name
        else:
            definition = _definition(config)
            if definition is None:
                continue
            ui = normalize_tool_ui_meta(definition.metadata)
            if ui is not None and not tool_allows_visibility(ui, "model"):
                continue
            gateway, descriptor, metadata = _bound_gateway(config, definition, name)
            tool = GatewayTool(
                descriptor, gateway, ToolCallContext.from_config(config), metadata=metadata
            )
            attach_tool_ref(tool, ref_from_config({**config, "definition_key": "mcp"}, name=name))
            headers = dict(config.get("mcp_transport_headers") or {})
        loaded.append(
            StrictMcpTool(
                tool=tool,
                server_id=server_id,
                mcp_tool_name=source,
                config=config,
                headers=headers,
                auth=dict(config.get("auth_config") or {}),
            )
        )
    return loaded


async def execute_app_tool(
    config: dict[str, Any], arguments: dict[str, Any], wire: AppWire
) -> ToolResult:
    definition = _definition(config)
    if not _accepted(config) or definition is None:
        return refused("tool_unavailable")
    gateway, descriptor, _ = _bound_gateway(
        config, definition, config["mcp_tool_name"], app_wire=wire
    )
    return await gateway.execute(
        ToolCallContext.from_config(config, app_invocation=True),
        PreparedCall(descriptor, str(uuid4()), arguments),
    )
