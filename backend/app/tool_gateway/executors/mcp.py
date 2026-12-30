from __future__ import annotations

from collections import Counter, defaultdict
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass, field
from typing import Any
from uuid import uuid4

from langchain_core.tools import BaseTool, StructuredTool

from app.agent_runtime.mcp_app_runtime import mcp_app_context, record_mcp_app_binding
from app.agent_runtime.mcp_auth_context import McpAuthContext
from app.agent_runtime.mcp_destination import mcp_destination_error
from app.config import settings
from app.mcp import decisions, review, sdk
from app.mcp import gateway as relay
from app.mcp.apps import normalize_tool_ui_meta, tool_allows_visibility
from app.tool_gateway.catalog import stand_in_metadata
from app.tool_gateway.contracts import (
    ExecutorKind,
    PreparedCall,
    ToolCallContext,
    ToolDescriptor,
    ToolResult,
)
from app.tool_gateway.executors.mcp_connection import (
    SUBSTITUTE_CONFIG,
    checkpoint_server_key,
    connection_for,
    server_scope,
    server_transport,
)
from app.tool_gateway.executors.mcp_target import McpTarget, destination_fingerprint
from app.tool_gateway.executors.mcp_transport import MCPToolWithRetry
from app.tool_gateway.gateway import Gateway
from app.tool_gateway.langchain import GatewayTool
from app.tool_gateway.names import historical_mcp_names, mcp_server_identity
from app.tool_gateway.registry import model_description, runtime_name, stored_aliases, stored_name
from app.tool_gateway.results import refused
from app.tools.keys import attach_tool_ref, ref_from_config
from app.tools.risk import ToolRiskLevel, mcp_tool_risk

AppWire = Callable[..., Awaitable[dict[str, Any]]]


@dataclass(frozen=True, slots=True)
class BoundMcpTool:
    tool: BaseTool
    server_id: str
    mcp_tool_name: str
    config: dict[str, Any] = field(repr=False)
    headers: dict[str, Any] = field(repr=False)
    auth: dict[str, Any] = field(repr=False)


@dataclass(frozen=True, slots=True)
class McpExecutor:
    kind: ExecutorKind = field(default="mcp", init=False)
    descriptor: ToolDescriptor
    target: McpTarget | None
    transport: MCPToolWithRetry | None = field(repr=False)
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
        if self.transport is None:
            return refused("connection_required")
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


def _connection_prompt(config: dict[str, Any], name: str) -> GatewayTool:
    """An unconnected account can only return a card. Bind no credentials or transport."""
    from copy import deepcopy

    source = str(config["mcp_tool_name"])
    definition = review.Definition.from_descriptor(config["mcp_approved_definition"])
    descriptor = ToolDescriptor(
        resource_key=f"mcp:{config['mcp_tool_id']}",
        executor="mcp",
        call_name=name,
        aliases=stored_aliases(config),
        source_name=source,
        description=model_description(config, definition.description),
        input_schema=sdk.model_schema(definition.input_schema),
        definition_fingerprint=review.fingerprint(source, definition, None),
        destination_fingerprint="",
        risk=mcp_tool_risk(source, metadata=definition.annotations, config=config),
        account_kind="per_user",
        connection_requirement=deepcopy(config[SUBSTITUTE_CONFIG]),
    )
    executor = McpExecutor(descriptor, None, None, {}, None)
    return GatewayTool(
        descriptor,
        Gateway(executor, timeout_seconds=settings.mcp_call_timeout),
        ToolCallContext.from_config(config),
        metadata=stand_in_metadata(
            ref_from_config({**config, "definition_key": "mcp"}, name=source)
        ),
    )


def _accepted(config: dict[str, Any]) -> bool:
    return bool(
        config.get("mcp_tool_id")
        and config.get("mcp_tool_name")
        and config.get("mcp_server_url")
        and config.get("mcp_server_transport", "streamable_http") in {"sse", "streamable_http"}
        and isinstance(config.get("mcp_approved_definition"), dict)
    )


def _legacy_lease_servers(configs: Sequence[dict[str, Any]]) -> dict[int, str]:
    """Restore pre-migration lease IDs when a server and a connection were not 1:1."""
    keys: dict[int, tuple[str, str]] = {}
    by_key: dict[str, set[str]] = defaultdict(set)
    by_server: dict[str, set[str]] = defaultdict(set)
    duplicates: Counter[tuple[str, str]] = Counter()
    for index, config in enumerate(configs):
        if stored_name(config) or config.get(SUBSTITUTE_CONFIG):
            continue
        server = str(config.get("mcp_server_id") or "")
        key = checkpoint_server_key(config)
        keys[index] = (server, key)
        duplicates[key, config["mcp_tool_name"]] += 1
        by_key[key].add(server)
        by_server[server].add(key)
    return {
        index: key
        for index, (server, key) in keys.items()
        if len(by_server[server]) > 1
        or (len(by_key[key]) > 1 and duplicates[key, configs[index]["mcp_tool_name"]] == 1)
    }


def selected_tools(configs: Sequence[dict[str, Any]], *, leased: bool) -> list[BoundMcpTool]:
    selected = [config for config in configs if _accepted(config) or config.get(SUBSTITUTE_CONFIG)]
    names = [runtime_name(config) for config in selected]
    counts = Counter(names)
    legacy = _legacy_lease_servers(selected) if leased else {}
    loaded: list[BoundMcpTool] = []
    for index, (config, name) in enumerate(zip(selected, names, strict=True)):
        source = str(config["mcp_tool_name"])
        substitute = bool(config.get(SUBSTITUTE_CONFIG))
        server = str(config.get("mcp_server_id") or "")
        key = legacy.get(index, "")
        if key:
            server = ""
        elif not server and not substitute:
            key = checkpoint_server_key(config)
        server_id = mcp_server_identity(server, key)
        if counts[name] > 1 and not stored_name(config):
            previous = historical_mcp_names(
                str(config.get("mcp_server_name") or ""), server, source, plan_key=key
            )
            name = previous[1] if leased else previous[0]
        tool: BaseTool
        headers: dict[str, Any] = {}
        if substitute:
            tool = _connection_prompt(config, name)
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
            attach_tool_ref(tool, ref_from_config({**config, "definition_key": "mcp"}, name=source))
            headers = dict(config.get("mcp_transport_headers") or {})
        loaded.append(
            BoundMcpTool(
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
