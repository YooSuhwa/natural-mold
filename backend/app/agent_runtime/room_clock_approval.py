"""Select the registered, read-only clock an agent explicitly asks its requester to approve."""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from typing import TYPE_CHECKING, Any
from uuid import UUID

from langchain_core.tools import BaseTool
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import load_only

from app.agent_runtime.recovery_read_tool import RecoverySafeReadTool
from app.agent_runtime.runtime.interrupts import saved_interrupt_on
from app.authz.org_context import OrgContext
from app.authz.runtime_access_planner import RuntimeAccessPlan
from app.conversation_gate.decisions import GateReason, GateRejected
from app.conversation_gate.policy import GatePolicy
from app.conversation_gate.room_approval_checkpoint import room_clock_policy_allows
from app.models.agent import Agent
from app.models.conversation_run import ConversationRun
from app.models.organization import Tenant
from app.models.tool import AgentToolLink, Tool
from app.tools.keys import ToolRef
from app.tools.risk import ToolRiskLevel

if TYPE_CHECKING:
    from app.agent_runtime.room_resource_connections import RoomToolConnection
    from app.authz.room_execution_context import RoomExecutionContext

_KEY = "builtin:current_datetime"
_NAME = "current_datetime"
_SELECTION = object()


class RoomClockTool(RecoverySafeReadTool):
    """The reviewed builtin instantiated for an authorized, selected Room resource."""


def is_room_clock_tool(tool: object) -> bool:
    return isinstance(tool, RoomClockTool) and tool.name == _NAME


def is_clock_resource(tool: object, context: OrgContext | None = None) -> bool:
    return (
        isinstance(tool, Tool)
        and tool.definition_key == _KEY
        and (
            (
                tool.is_system is True
                and tool.user_id is None
                and tool.org_id is None
                and tool.tenant_id is None
            )
            or (
                tool.is_system is False
                and context is not None
                and (tool.org_id, tool.tenant_id) == (context.org_id, context.tenant_id)
            )
        )
        and tool.enabled is True
        and tool.registration_state == "approved"
        and tool.credential_mode == "none"
        and tool.credential_id is None
        and tool.parameters in ({}, None)
    )


def _unconditional_approval(setting: object) -> bool:
    if setting is True:
        return True
    if not isinstance(setting, dict) or set(setting) != {"allowed_decisions"}:
        return False
    decisions = setting["allowed_decisions"]
    return decisions == ["approve", "reject"] or decisions == ["reject", "approve"]


def clock_approval_configured(configs: Iterable[Mapping[str, Any]] | None) -> bool:
    saved = saved_interrupt_on(configs)
    return _unconditional_approval(saved.get(_NAME)) or _unconditional_approval(saved.get(_KEY))


async def require_enabled_clock(db: AsyncSession, tenant_id: UUID) -> None:
    """The company's live resource switch and risk floor apply while an approval waits."""
    from app.guardrails.policy import tool_risk_from_settings

    settings = await db.scalar(select(Tenant.settings).where(Tenant.id == tenant_id))
    risk = await tool_risk_from_settings(db, tenant_id, settings, resource_key=_KEY)
    if risk is not None and risk.blocks(ToolRef(_KEY, _NAME), ToolRiskLevel.READ_ONLY):
        raise GateRejected(GateReason.POLICY_BLOCKED)


async def recheck_locked_clock(
    db: AsyncSession, room: RoomExecutionContext, tools: tuple[RoomToolConnection, ...]
) -> None:
    """Refresh the original clock, link and policies after acquiring the execution locks."""
    from app.conversation_gate.room_delivery import room_policy_semantic_digest
    from app.conversation_gate.room_text import read_room_text_policy

    for connection in tools:
        if connection.clock_policy_digest is None:
            continue
        row = (
            await db.execute(
                select(Tool, Agent.middleware_configs)
                .join(AgentToolLink, AgentToolLink.tool_id == Tool.id)
                .join(Agent, Agent.id == AgentToolLink.agent_id)
                .where(
                    Agent.id == room.agent_id,
                    AgentToolLink.link_status == "active",
                    Tool.id == connection.resource_id,
                    Tool.definition_key == _KEY,
                )
                .options(
                    load_only(
                        Tool.id,
                        Tool.definition_key,
                        Tool.is_system,
                        Tool.user_id,
                        Tool.org_id,
                        Tool.tenant_id,
                        Tool.enabled,
                        Tool.registration_state,
                        Tool.credential_mode,
                        Tool.credential_id,
                        Tool.parameters,
                    )
                )
                .execution_options(populate_existing=True)
            )
        ).one_or_none()
        if (
            row is None
            or not is_clock_resource(row[0], room)
            or not clock_approval_configured(row[1])
        ):
            raise GateRejected(GateReason.STALE_POLICY)
        policy = await read_room_text_policy(db, room.tenant_id)
        if room_policy_semantic_digest(policy) != connection.clock_policy_digest:
            raise GateRejected(GateReason.STALE_POLICY)
        await require_enabled_clock(db, room.tenant_id)


def room_clock_configs(
    plan: RuntimeAccessPlan | None,
    policy: GatePolicy | None,
    configs: Iterable[Mapping[str, Any]] | None,
) -> list[dict[str, Any]]:
    if (
        plan is None
        or policy is None
        or not room_clock_policy_allows(policy)
        or not clock_approval_configured(configs)
    ):
        return []
    selected = [
        link.tool_id
        for link in plan.tool_links
        if link.link_status == "active" and is_clock_resource(link.tool, plan.subject.context)
    ]
    if len(selected) != 1:
        return []
    from app.conversation_gate.room_delivery import room_policy_semantic_digest

    return [
        {
            "definition_key": _KEY,
            "tool_id": str(selected[0]),
            "room_credential_mode": "none",
            "room_clock_policy_digest": room_policy_semantic_digest(policy),
            "_room_clock_selection": _SELECTION,
        }
    ]


def is_room_clock_config(config: Mapping[str, Any]) -> bool:
    return (
        config.get("_room_clock_selection") is _SELECTION and config.get("definition_key") == _KEY
    )


def selected_clock_id(configs: Iterable[Mapping[str, Any]]) -> UUID | None:
    return next(
        (UUID(str(item["tool_id"])) for item in configs if is_room_clock_config(item)), None
    )


def bind_run_clock(
    run: ConversationRun, resource_id: UUID | None, *, recovering: bool = False
) -> None:
    """Bind the first graph's selected resource before any side effect or persisted card."""
    metadata = run.metadata_json or {}
    resource = str(resource_id) if resource_id else None
    if recovering or "room_approval_clock_id" in metadata:
        if metadata.get("room_approval_clock_id") != resource:
            raise GateRejected(GateReason.INVALID_ADMISSION)
    elif resource is not None:
        run.metadata_json = {**metadata, "room_approval_clock_id": resource}


def settle_room_clock(
    policy: GatePolicy | None, tools: list[BaseTool], interrupts: dict[str, Any] | bool | None
) -> tuple[list[BaseTool], dict[str, Any] | bool | None, bool]:
    """Honor both the explicit selection and the final company/tool approval decision."""
    if not any(is_room_clock_tool(tool) for tool in tools):
        return tools, interrupts, False
    if (
        room_clock_policy_allows(policy)
        and isinstance(interrupts, dict)
        and _unconditional_approval(interrupts.get(_NAME))
        and sum(tool.name == _NAME for tool in tools) == 1
    ):
        return tools, {**interrupts, _NAME: {"allowed_decisions": ["approve", "reject"]}}, True
    return [tool for tool in tools if not is_room_clock_tool(tool)], interrupts, False
