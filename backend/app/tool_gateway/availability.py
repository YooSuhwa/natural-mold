from __future__ import annotations

import logging
from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field, replace
from typing import TYPE_CHECKING
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.approvals import emergency
from app.authz import tool_blocks
from app.authz.org_context import OrgContext
from app.authz.organization_execution_gateway import acquire_execution_proof
from app.authz.private_actor import require_private_actor
from app.authz.registration_state import registered
from app.authz.tool_definitions import DefinitionPin
from app.chat_recovery.fence import current_run_fence
from app.database import SessionTenant
from app.guardrails.policy import tool_risk_from_settings
from app.models.emergency_stop import EmergencyStop
from app.models.organization import Tenant
from app.models.tool import AgentToolLink, Tool
from app.tool_gateway.contracts import PreparedCall, ToolCallContext, ToolDescriptor
from app.tools.keys import ToolRef
from app.tools.tiers import current_tier

if TYPE_CHECKING:
    from app.agent_runtime.runtime_config import PreparedRunLease

logger = logging.getLogger(__name__)


@dataclass(frozen=True, slots=True)
class _LeaseCall:
    lease: PreparedRunLease = field(repr=False)
    descriptor: ToolDescriptor = field(repr=False)
    call_id: str


_admission: ContextVar[_LeaseCall | None] = ContextVar("admitted_external_call", default=None)


@contextmanager
def admitted_external_call(
    lease: PreparedRunLease, descriptor: ToolDescriptor, call_id: str
) -> Iterator[None]:
    token = _admission.set(_LeaseCall(lease, descriptor, call_id))
    try:
        yield
    finally:
        _admission.reset(token)


async def prove_archived_dispatch(
    db: AsyncSession, ctx: ToolCallContext, call: PreparedCall
) -> bool:
    """Recheck membership with the live permit for this exact external call."""
    admission = _admission.get()
    if (
        not admission
        or admission.descriptor is not call.descriptor
        or admission.call_id != call.call_id
    ):
        return False
    from app.agent_runtime.runtime_hydration_guard import active_lease_run

    binding = admission.lease.binding
    if (
        binding.independent_job
        or binding.room_context is not None
        or ctx.workflow_run_id
        or ctx.run_id != str(binding.run_id)
        or active_lease_run() != ctx.run_id
        or ctx.tenant_id != str(binding.tenant_id)
        or ctx.org_id != str(binding.org_id)
        or ctx.user_id != str(binding.user_id)
        or (ctx.conversation_id and ctx.conversation_id != str(binding.conversation_id))
    ):
        return False
    context = OrgContext(binding.org_id, binding.tenant_id, binding.user_id)
    await acquire_execution_proof(db, context, lease=admission.lease)
    return True


def call_context(ctx: ToolCallContext) -> ToolCallContext:
    fence = current_run_fence()
    if not fence or ctx.workflow_run_id:
        return ctx
    return replace(
        ctx,
        tenant_id=ctx.tenant_id or str(fence.tenant.tenant_id),
        org_id=ctx.org_id or str(fence.tenant.org_id),
        user_id=ctx.user_id or str(fence.tenant.user_id),
        agent_id=ctx.agent_id or (str(fence.main_tool_owner) if fence.main_tool_owner else None),
        run_id=ctx.run_id or str(fence.run_id),
        conversation_id=ctx.conversation_id or str(fence.conversation_id),
    )


async def _judged(
    db: AsyncSession, tenant_id: UUID, key: str, name: str, server: str | None = None
) -> ToolRef:
    """The tool at the tier in effect. Its name alone says less than its description does."""
    info = await current_tier(db, tenant_id, key)
    return ToolRef(key, name, server, effective_tier=info.effective_tier if info else None)


async def _check(
    db: AsyncSession, tenant_id: UUID, ctx: ToolCallContext, call: PreparedCall
) -> str | None:
    descriptor = call.descriptor
    tenant = await db.get(Tenant, tenant_id, populate_existing=True)
    if tenant is None or tenant.status != "active":
        return tool_blocks.UNKNOWN
    actor = UUID(ctx.user_id) if ctx.user_id else None
    org_id = UUID(ctx.org_id) if ctx.org_id else None
    agent_id = UUID(ctx.agent_id) if ctx.agent_id else None
    if actor and org_id and not await prove_archived_dispatch(db, ctx, call):
        await require_private_actor(db, OrgContext(org_id, tenant_id, actor))
    if agent_id and await emergency.stop_for_agent(db, tenant_id=tenant_id, agent_id=agent_id):
        return tool_blocks.STOPPED
    if actor and await db.scalar(
        select(EmergencyStop.id)
        .where(
            EmergencyStop.tenant_id == tenant_id,
            EmergencyStop.status == "active",
            EmergencyStop.scope_type == "user",
            EmergencyStop.scope_id == actor,
        )
        .limit(1)
    ):
        return tool_blocks.STOPPED
    key = descriptor.resource_key
    bound = (
        key.removeprefix("tool:")
        if key.startswith("tool:")
        else (ctx.tool_id if descriptor.executor == "builtin" else None)
    )
    if await db.scalar(
        emergency.active_tool_stop(tenant_id, key, *([f"tool:{bound}"] if bound else []))
    ):
        return tool_blocks.STOPPED
    if bound and descriptor.executor in ("http", "builtin"):
        tool_id = UUID(bound)
        tool = await db.get(Tool, tool_id, populate_existing=True)
        if not tool or not tool.enabled:
            return tool_blocks.TOOL_OFF
        if not registered(tool):
            return tool_blocks.NOT_REGISTERED
        shared = tool.is_system and tool.tenant_id is None and tool.org_id is None
        if not shared and (tool.tenant_id != tenant_id or (org_id and tool.org_id != org_id)):
            return tool_blocks.BLOCKED
        if tool.definition_key != descriptor.source_name:
            return "definition_changed"
        if agent_id and org_id:
            link = await db.get(AgentToolLink, (agent_id, tool_id), populate_existing=True)
            if not link or link.link_status != "active":
                return tool_blocks.BLOCKED
            if ctx.execution_definition is not None:
                current = DefinitionPin.function(tenant_id, tool, link.required)
                if tuple(current.fields()["execution_definition"]) != ctx.execution_definition:
                    return "definition_changed"
    keys = tuple(
        dict.fromkeys(k for k in (key, ctx.server_key, f"tool:{bound}" if bound else None) if k)
    )
    policy = await tool_risk_from_settings(db, tenant_id, tenant.settings, resource_key=keys)
    if policy:
        level = descriptor.risk.risk_level
        ref = await _judged(db, tenant_id, key, descriptor.call_name, ctx.server_key)
        if policy.blocks(ref, level):
            return tool_blocks.BLOCKED
        if bound and key != f"tool:{bound}":
            ref = await _judged(db, tenant_id, f"tool:{bound}", descriptor.call_name)
            if policy.blocks(ref, level):
                return tool_blocks.BLOCKED
    return None


async def execution_refusal(
    ctx: ToolCallContext, call: PreparedCall, session: AsyncSession | None = None
) -> str | None:
    if not ctx.tenant_id:
        return (
            tool_blocks.UNKNOWN
            if ctx.run_id or ctx.workflow_run_id or ctx.org_id or ctx.agent_id
            else None
        )
    try:
        tenant_id = UUID(ctx.tenant_id)
        if session is not None:
            return await _check(session, tenant_id, ctx, call)
        async with tool_blocks.tenant_session(
            SessionTenant(tenant_id), maker=emergency.async_session
        ) as db:
            return await _check(db, tenant_id, ctx, call)
    except Exception:
        logger.warning("tool policy unavailable at dispatch")
        return tool_blocks.UNKNOWN
