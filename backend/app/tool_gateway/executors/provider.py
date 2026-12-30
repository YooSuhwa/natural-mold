from __future__ import annotations

import asyncio
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any
from uuid import UUID

from langgraph.errors import GraphBubbleUp

from app.authz.org_context import OrgContext
from app.chat_recovery.review_dispatch import before_transport
from app.config import settings
from app.connections import service
from app.connections.contracts import UnknownExecution, Unsupported
from app.conversation_gate.decisions import GateRejected
from app.conversation_gate.private_inputs import authorize_arguments, restore, scrub
from app.exceptions import AppError, ExternalServiceError
from app.tool_gateway.contracts import (
    ExecutorKind,
    PreparedCall,
    ToolCallContext,
    ToolDescriptor,
    ToolResult,
)
from app.tool_gateway.executors.common import fingerprint
from app.tool_gateway.gateway import Gateway
from app.tool_gateway.langchain import GatewayTool
from app.tool_gateway.provider_catalog import (
    ProviderEntry,
    profile_revision,
    registered_entry,
    selected_provider_profile,
    selects_account,
)
from app.tool_gateway.results import refused
from app.tools.keys import attach_tool_ref
from app.tools.risk import ToolRiskLevel


def _uncertain(read_only: bool) -> ToolResult:
    if read_only:
        return ToolResult("timeout", "연결 서비스에서 조회 결과를 받지 못했습니다.")
    return ToolResult(
        "unknown",
        "요청 결과를 확인하지 못했습니다. 연결한 서비스에서 결과를 확인해 주세요.",
        may_have_run=True,
    )


@dataclass(frozen=True, slots=True)
class ProviderExecutor:
    entry: ProviderEntry
    tool: ToolDescriptor
    profile_id: str | None

    @property
    def kind(self) -> ExecutorKind:
        return "provider"

    async def describe(self, ctx: ToolCallContext) -> tuple[ToolDescriptor, ...]:
        return (self.tool,)

    async def invoke(
        self,
        ctx: ToolCallContext,
        call: PreparedCall,
        account: Any,
        *,
        deadline: float,
    ) -> ToolResult:
        from app.database import async_session, tenant_session

        if not (ctx.org_id and ctx.tenant_id and ctx.user_id and ctx.profile_id):
            return refused("connection_required")
        if ctx.profile_id != self.profile_id or selects_account(call.arguments):
            return refused("invalid_arguments")
        if call.descriptor != self.tool or self.entry.tool != self.tool:
            return refused("definition_changed")
        try:
            scope = OrgContext(UUID(ctx.org_id), UUID(ctx.tenant_id), UUID(ctx.user_id))
        except ValueError:
            return refused("connection_required")
        args = dict(call.arguments)
        reviewed = await authorize_arguments(
            f"{self.entry.source} · {self.entry.action.name}",
            [
                self.entry.key,
                ctx.profile_id,
                ctx.connection_revision,
                self.tool.definition_fingerprint,
            ],
            args,
        )
        if reviewed is None:
            return refused("tool_blocked")
        key = fingerprint(
            [
                ctx.tenant_id,
                ctx.org_id,
                ctx.user_id,
                ctx.profile_id,
                ctx.conversation_id or ctx.run_id or ctx.workflow_run_id,
                call.call_id,
                self.entry.key,
            ]
        )
        started = False
        try:
            async with (
                asyncio.timeout_at(deadline),
                tenant_session(scope, maker=async_session) as db,
            ):
                profile = await selected_provider_profile(db, scope, self.entry.key, ctx.profile_id)
                if profile is None or profile_revision(profile) != ctx.connection_revision:
                    return refused("connection_required")
                revision = profile.credential_revision
                actions = await service.list_provider_tools(
                    db, scope, profile.id, expected_revision=revision
                )
                if self.entry.action not in actions:
                    return refused("definition_changed")
                await before_transport()
                now = asyncio.get_running_loop().time()
                if now >= deadline:
                    return refused("availability_unknown")
                started = True
                try:
                    result = await service.invoke_provider(
                        db,
                        scope,
                        profile.id,
                        self.entry.action,
                        restore(args, reviewed),
                        idempotency_key=key,
                        expected_revision=revision,
                        deadline=now + (deadline - now) * 0.95,
                    )
                except UnknownExecution:
                    await db.commit()
                    return _uncertain(self.entry.level == ToolRiskLevel.READ_ONLY)
                await db.commit()
        except (GateRejected, GraphBubbleUp):
            raise
        except ExternalServiceError:
            return refused("availability_unknown")
        except (AppError, Unsupported):
            return refused("connection_required")
        except Exception:
            if started:
                return _uncertain(self.entry.level == ToolRiskLevel.READ_ONLY)
            return refused("availability_unknown")
        content = await scrub(result.content, reviewed) if reviewed else result.content
        return ToolResult("tool_error" if result.is_error else "success", content)


def provider_executor(config: Mapping[str, Any]) -> ProviderExecutor:
    entry = registered_entry(str(config.get("resource_key") or ""))
    if not entry or entry.info.tool_fingerprint != config.get("tool_fingerprint"):
        raise ValueError("연결한 기능의 정의가 바뀌었습니다. 다시 확인해 주세요.")
    return ProviderExecutor(entry, entry.tool, config.get("profile_id"))


def build_provider_tool(config: Mapping[str, Any]) -> GatewayTool | None:
    try:
        executor = provider_executor(config)
    except ValueError:
        return None
    entry = executor.entry
    tool = GatewayTool(
        executor.tool,
        Gateway(executor, timeout_seconds=settings.tool_call_timeout),
        ToolCallContext.from_config(config),
        metadata={
            "resource_key": entry.key,
            "server_name": entry.service,
            "search_text": " ".join(
                (
                    entry.service,
                    entry.definition,
                    entry.action.key,
                    entry.source,
                    executor.tool.description,
                )
            ),
            "pinned": False,
        },
    )
    attach_tool_ref(tool, entry.ref)
    return tool
