from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any, Literal, Protocol

from langchain_core.runnables import RunnableConfig

from app.agent_runtime.write_failure import WriteFailure
from app.tools.risk import ToolRiskMetadata

ExecutorKind = Literal["mcp", "http", "builtin", "workflow", "provider"]
Outcome = Literal["success", "tool_error", "refused", "timeout", "unknown"]


@dataclass(frozen=True, slots=True)
class ToolDescriptor:
    resource_key: str
    executor: ExecutorKind
    call_name: str
    aliases: tuple[str, ...]
    source_name: str
    description: str
    input_schema: Mapping[str, Any]
    definition_fingerprint: str
    destination_fingerprint: str
    risk: ToolRiskMetadata
    account_kind: Literal["none", "shared", "per_user", "provider"]
    connection_requirement: Mapping[str, Any] | None = field(default=None, repr=False, kw_only=True)


@dataclass(frozen=True, slots=True, kw_only=True)
class ToolCallContext:
    tenant_id: str | None = None
    org_id: str | None = None
    user_id: str | None = None
    agent_id: str | None = None
    run_id: str | None = None
    workflow_run_id: str | None = None
    conversation_id: str | None = None
    explicit_invocation: bool = False
    app_invocation: bool = False
    profile_id: str | None = None
    credential_id: str | None = None
    credential_subject_user_id: str | None = None
    connection_revision: str | None = None
    tool_id: str | None = None
    server_key: str | None = None
    execution_definition: tuple[Any, ...] | None = field(default=None, repr=False)
    config: RunnableConfig | None = field(default=None, repr=False, compare=False)
    borrowed_values: tuple[str, ...] = field(default=(), repr=False, compare=False)

    @classmethod
    def from_config(
        cls,
        config: Mapping[str, Any],
        *,
        explicit_invocation: bool = False,
        app_invocation: bool = False,
    ) -> ToolCallContext:
        from app.tool_gateway.borrowed_keys import borrowed_values

        def identity(key: str) -> str | None:
            return str(config[key]) if config.get(key) else None

        return cls(
            tenant_id=identity("tenant_id"),
            explicit_invocation=explicit_invocation,
            app_invocation=app_invocation,
            org_id=identity("org_id"),
            user_id=identity("scope_user_id") or identity("user_id"),
            agent_id=identity("agent_id"),
            run_id=identity("run_id"),
            conversation_id=identity("conversation_id"),
            profile_id=identity("profile_id"),
            credential_id=identity("credential_id") or identity("mcp_credential_id"),
            credential_subject_user_id=identity("credential_subject_user_id"),
            connection_revision=identity("credential_connection_revision")
            or identity("execution_credential_revision"),
            tool_id=identity("tool_id"),
            execution_definition=tuple(config["execution_definition"])
            if isinstance(config.get("execution_definition"), list | tuple)
            else None,
            server_key=f"mcp_server:{server}" if (server := identity("mcp_server_id")) else None,
            borrowed_values=borrowed_values(config),
        )


@dataclass(frozen=True, slots=True)
class PreparedCall:
    descriptor: ToolDescriptor
    call_id: str
    arguments: Mapping[str, Any] = field(repr=False)
    asked: Mapping[str, Any] | None = field(default=None, repr=False)

    @property
    def reviewed(self) -> Mapping[str, Any]:
        """What the approval card shows: the call without the defaults the tool fills in.

        A value the tool drops, such as a recipient its owner has fixed, is never sent.
        A card that showed one has to be shown again with what is.
        """
        if self.asked is None or self.asked.keys() - self.arguments.keys():
            return self.arguments
        return self.asked


@dataclass(frozen=True, slots=True)
class Allow:
    call: PreparedCall


@dataclass(frozen=True, slots=True)
class NeedsApproval:
    call: PreparedCall


@dataclass(frozen=True, slots=True)
class NeedsConnection:
    call: PreparedCall


@dataclass(frozen=True, slots=True)
class Deny:
    reason: str


@dataclass(frozen=True, slots=True)
class Invalid:
    reason: str


PrepareDecision = Allow | NeedsApproval | NeedsConnection | Deny | Invalid


@dataclass(frozen=True, slots=True)
class ToolResult:
    outcome: Outcome
    content: Any = field(repr=False)
    artifact: Any = field(default=None, repr=False)
    may_have_run: bool = field(default=False, kw_only=True)
    http_status: int | None = field(default=None, kw_only=True)
    reason: str | None = field(default=None, kw_only=True)
    write_failure: WriteFailure | None = field(default=None, kw_only=True)


class ToolGateway(Protocol):
    async def list_for_agent(self, ctx: ToolCallContext) -> Sequence[ToolDescriptor]: ...

    async def prepare(
        self,
        ctx: ToolCallContext,
        call_id: str,
        name: str,
        arguments: Mapping[str, Any],
    ) -> PrepareDecision: ...

    async def execute(self, ctx: ToolCallContext, call: PreparedCall) -> ToolResult: ...


class Executor(Protocol):
    @property
    def kind(self) -> ExecutorKind: ...

    async def describe(self, ctx: ToolCallContext) -> Sequence[ToolDescriptor]: ...

    async def invoke(
        self, ctx: ToolCallContext, call: PreparedCall, account: Any, *, deadline: float
    ) -> ToolResult: ...
