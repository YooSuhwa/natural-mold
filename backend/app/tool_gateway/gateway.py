from __future__ import annotations

import asyncio
import math
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any

from langgraph.errors import GraphInterrupt
from sqlalchemy.ext.asyncio import AsyncSession

from app.tool_gateway.argument_check import arguments_fit
from app.tool_gateway.availability import call_context, execution_refusal
from app.tool_gateway.borrowed_keys import without_borrowed
from app.tool_gateway.contracts import (
    Allow,
    Deny,
    Executor,
    Invalid,
    NeedsApproval,
    NeedsConnection,
    PreparedCall,
    PrepareDecision,
    ToolCallContext,
    ToolDescriptor,
    ToolResult,
)
from app.tool_gateway.limits import dispatch_limit, reserve_alone
from app.tool_gateway.registry import ToolNameAmbiguous, resolve_name
from app.tool_gateway.results import refused


async def _valid_arguments(
    ctx: ToolCallContext, tool: ToolDescriptor, arguments: Mapping[str, Any]
) -> bool:
    return isinstance(arguments, Mapping) and await arguments_fit(
        dict(tool.input_schema), dict(arguments), ctx.user_id or ctx.tenant_id or ""
    )


@dataclass(frozen=True, slots=True)
class Gateway:
    executor: Executor = field(repr=False)
    timeout_seconds: float = field(kw_only=True)
    account: Any = field(default=None, repr=False, kw_only=True)
    session: AsyncSession | None = field(default=None, repr=False, kw_only=True)

    def __post_init__(self) -> None:
        if self.timeout_seconds <= 0 or not math.isfinite(self.timeout_seconds):
            raise ValueError("invalid_tool_timeout")

    def on_auth_rejection(self, handler: Any) -> None:
        if setter := getattr(self.executor, "on_auth_rejection", None):
            setter(handler)

    async def list_for_agent(self, ctx: ToolCallContext) -> Sequence[ToolDescriptor]:
        return tuple(
            tool
            for tool in await self.executor.describe(ctx)
            if tool.executor == self.executor.kind
        )

    async def prepare(
        self,
        ctx: ToolCallContext,
        call_id: str,
        name: str,
        arguments: Mapping[str, Any],
    ) -> PrepareDecision:
        try:
            tool = resolve_name(await self.list_for_agent(ctx), name)
        except ToolNameAmbiguous:
            return Deny("tool_name_ambiguous")
        if tool is None:
            return Deny("tool_unavailable")
        ctx = call_context(ctx)
        if not call_id or not await _valid_arguments(ctx, tool, arguments):
            return Invalid("invalid_arguments")
        call = PreparedCall(tool, call_id, dict(arguments))
        if tool.connection_requirement is not None:
            return NeedsConnection(call)
        if reason := await execution_refusal(ctx, call, self.session):
            return Deny(reason)
        if tool.account_kind == "provider" and not ctx.profile_id:
            return NeedsConnection(call)
        if ctx.tenant_id:
            from app.tool_gateway.dispatch import begin_dispatch

            checked = await begin_dispatch(ctx, call, self.session, preview=True)
            if checked.refusal and checked.refusal not in {
                "approval_required",
                "connection_required",
            }:
                return Deny(checked.refusal)
            if checked.refusal == "connection_required" or (
                tool.account_kind in {"per_user", "provider"}
                and not (ctx.credential_id or ctx.profile_id)
            ):
                return NeedsConnection(call)
            if checked.refusal == "approval_required":
                return NeedsApproval(call)
        elif tool.risk.requires_approval:
            return NeedsApproval(call)
        return Allow(call)

    async def execute(self, ctx: ToolCallContext, call: PreparedCall) -> ToolResult:
        try:
            current = resolve_name(await self.list_for_agent(ctx), call.descriptor.call_name)
        except ToolNameAmbiguous:
            return refused("tool_name_ambiguous")
        if current is None or current != call.descriptor:
            return refused("definition_changed")
        ctx = call_context(ctx)
        if not call.call_id or not await _valid_arguments(ctx, call.descriptor, call.arguments):
            return refused("invalid_arguments")
        if call.descriptor.account_kind == "provider" and not ctx.profile_id:
            return refused("connection_required")
        if current.connection_requirement is not None:
            from app.agent_runtime.mcp_auth_context import substitute_result

            content, artifact = substitute_result(
                dict(current.connection_requirement), current.call_name
            )
            return ToolResult("refused", content, artifact, reason="connection_required")
        if reason := await execution_refusal(ctx, call, self.session):
            return refused(reason)
        limit = await dispatch_limit(ctx, call, self.session)
        if isinstance(limit, str):
            return refused(limit)
        from app.chat_recovery.receipts import current_dispatch
        from app.tool_gateway.dispatch import begin_dispatch, finish_dispatch

        deadline = asyncio.get_running_loop().time() + self.timeout_seconds
        if self.executor.kind == "workflow":
            from app.tool_gateway.executors.workflow import WorkflowExecutor

            if isinstance(self.executor, WorkflowExecutor):
                existing = await self.executor.read_existing(ctx, call, deadline=deadline)
                if existing is not None:
                    return existing
        dispatch = await begin_dispatch(ctx, call, self.session, max_calls_per_minute=limit)
        if dispatch.refusal:
            if dispatch.refusal == "tool_rate_limited":
                return refused(dispatch.refusal)
            preflight = getattr(self.executor, "preflight_refusal", None)
            if preflight and (blocked := await preflight(ctx, call)):
                return blocked
            return refused(dispatch.refusal, dispatch.answer)
        if not ctx.run_id or ctx.app_invocation:
            reason = await reserve_alone(ctx, call, limit, self.session)
            if reason:
                return refused(reason)
        pending = current_dispatch(call.call_id)
        if pending and pending.claim:
            await pending.claim()
        try:
            result = await self.executor.invoke(ctx, call, self.account, deadline=deadline)
        except GraphInterrupt:
            if self.executor.kind == "workflow":
                await finish_dispatch(ctx, dispatch, call, ToolResult("success", ""))
            raise
        result = without_borrowed(result, ctx.borrowed_values)
        await finish_dispatch(ctx, dispatch, call, result)
        return result
