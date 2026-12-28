"""Company policy per tool or MCP server (tool-governance-plan 3.4, 3.10).

Company administrators (``can_manage_tenant``, as the guardrail policy) switch a tool off,
give it a default approval mode and restrict the modes anything below may use. A save is
validated as the run will read it (``tool_risk.tool_policy_from_json``), names only a tool
this company can see, and is audited with before/after values. ``impact`` lists the agent
settings a change would stop applying, before it is saved.
"""

from __future__ import annotations

import asyncio
import uuid
from dataclasses import asdict, replace
from typing import Any, Final

from pydantic import ValidationError as PydanticValidationError
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.agent_runtime.runtime_policy import ToolApprovalToolV1, resolve_runtime_policy
from app.authz.audit_actions import RESOURCE_POLICY_UPDATED
from app.exceptions import NotFoundError, ValidationError
from app.guardrails import policy as guardrail_policy
from app.guardrails.tool_risk import (
    MAX_TOOL_POLICIES,
    InvalidToolRiskError,
    ToolPolicy,
    level_of,
    tool_policy_from_json,
)
from app.models.agent import Agent
from app.models.mcp_server import McpServer
from app.models.mcp_tool import McpTool
from app.models.organization import Tenant
from app.models.resource_policy import ResourcePolicy
from app.models.skill import Skill
from app.models.tool import Tool
from app.schemas.guardrails import (
    ToolPolicyImpactAgent,
    ToolPolicyImpactOut,
    ToolPolicyOut,
    ToolPolicySaved,
    ToolPolicyTarget,
    ToolPolicyUpdate,
    ToolPolicyWarning,
)
from app.services.guardrails_admin import CompanyMutation, _audit, _company_admin
from app.services.tenants.versioning import bump_timestamp, require_current_version
from app.services.tool_tiers_admin import require_fingerprint
from app.tenancy.admin_context import (
    TenantAdminContext,
    TenantAdminTarget,
    load_tenant_admin_context,
)
from app.tool_gateway.provider_catalog import ProviderEntry, available_entry, catalog_tools
from app.tools.keys import DELEGATION_TOOL, SKILL_TOOL, builtin_key, is_key, server_key
from app.tools.risk import (
    ToolRiskLevel,
    execute_in_skill_risk,
    risk_from_tool_config,
)
from app.tools.tiers import (
    builtin_tier,
    can_preapprove,
    current_tier,
    mcp_level,
    mcp_tier,
    skill_tier,
    tool_tier,
    visible,
)

NOT_FOUND: Final = "TOOL_POLICY_TARGET_NOT_FOUND"
INVALID: Final = "TOOL_POLICY_INVALID"
IMPACT_LIMIT: Final = 200
_BUILTIN_DEFINITIONS: Final = (
    "builtin:web_search",
    "builtin:web_scraper",
    "builtin:current_datetime",
    "builtin:resolve_relative_date",
)
_BUILTIN_NAMES: Final = ("write_file", "edit_file", "execute")


def _mcp_target(tool: McpTool, server: McpServer) -> ToolPolicyTarget:
    return ToolPolicyTarget(
        key=f"mcp:{tool.id}",
        name=tool.name,
        kind="mcp_tool",
        server_key=server_key(server.id),
        source=server.name,
        risk_level=mcp_level(tool, server).value,
        **asdict(mcp_tier(tool, server)),
        tier_editable=not server.is_system,
    )


def _provider_target(entry: ProviderEntry) -> ToolPolicyTarget:
    return ToolPolicyTarget(
        key=entry.key,
        name=entry.action.name,
        kind="provider",
        source=entry.source,
        risk_level=entry.level.value,
        **asdict(entry.info),
        tier_editable=False,
    )


def _tool_target(row: Tool) -> ToolPolicyTarget:
    return ToolPolicyTarget(
        key=f"tool:{row.id}",
        name=row.name,
        kind="tool",
        risk_level=risk_from_tool_config({"definition_key": row.definition_key}).risk_level.value,
        **asdict(tool_tier(row)),
        tier_editable=not row.is_system,
    )


def _skill_target(skill: Skill) -> ToolPolicyTarget:
    """A skill runs code through ``execute_in_skill``, whatever it says of itself (3.8)."""
    return ToolPolicyTarget(
        key=f"skill:{skill.id}",
        name=skill.name,
        kind="skill",
        **asdict(skill_tier(skill)),
        server_key=builtin_key(SKILL_TOOL),
        risk_level=execute_in_skill_risk().risk_level.value,
    )


def _agent_target(agent: Agent) -> ToolPolicyTarget:
    """An agent as something another agent hands work to: asking is before delegation."""
    return ToolPolicyTarget(
        key=f"agent:{agent.id}",
        name=agent.name,
        kind="agent",
        server_key=builtin_key(DELEGATION_TOOL),
    )


def _agents(tenant_id: uuid.UUID) -> Any:
    return (
        Agent.tenant_id == tenant_id,
        Agent.runtime_profile == "standard",
        Agent.archived_at.is_(None),
    )


def _builtins() -> list[ToolPolicyTarget]:
    from app.agent_runtime.tool_factory import create_builtin_tool

    found: dict[str, ToolPolicyTarget] = {}
    for definition in _BUILTIN_DEFINITIONS:
        tool = create_builtin_tool(definition)
        if tool is not None:
            found[tool.name] = ToolPolicyTarget(
                key=builtin_key(tool.name),
                name=tool.name,
                kind="builtin",
                risk_level=level_of(tool).value,
            )
    for name in _BUILTIN_NAMES:
        found[name] = ToolPolicyTarget(
            key=builtin_key(name), name=name, kind="builtin", risk_level=level_of(name).value
        )
    found["execute_in_skill"] = ToolPolicyTarget(
        key=builtin_key("execute_in_skill"),
        name="execute_in_skill",
        kind="builtin",
        risk_level=execute_in_skill_risk().risk_level.value,
    )
    return [
        target.model_copy(update=asdict(builtin_tier(target.name)))
        for target in sorted(found.values(), key=lambda item: item.name)
    ]


async def _admin(db: AsyncSession, context: TenantAdminContext) -> uuid.UUID:
    """Reads that list the company's tools and agents are for its administrators too."""
    fresh = await load_tenant_admin_context(
        db, context.actor, TenantAdminTarget(context.tenant.id, permission="can_manage_tenant")
    )
    return fresh.tenant.id


async def targets(db: AsyncSession, context: TenantAdminContext) -> list[ToolPolicyTarget]:
    """Everything a policy of this company can name."""
    return await _targets(db, await _admin(db, context))


async def _targets(db: AsyncSession, tenant_id: uuid.UUID) -> list[ToolPolicyTarget]:
    result: list[ToolPolicyTarget] = []
    servers = list(
        await db.scalars(
            select(McpServer).where(visible(McpServer, tenant_id)).order_by(McpServer.name)
        )
    )
    by_id = {server.id: server for server in servers}
    for server in servers:
        result.append(
            ToolPolicyTarget(key=f"mcp_server:{server.id}", name=server.name, kind="mcp_server")
        )
    if by_id:
        tools = await db.scalars(
            select(McpTool).where(McpTool.server_id.in_(by_id)).order_by(McpTool.name, McpTool.id)
        )
        remote = [(tool, by_id[tool.server_id]) for tool in tools]
        result.extend(await asyncio.to_thread(lambda: [_mcp_target(*pair) for pair in remote]))
    rows = await db.scalars(select(Tool).where(visible(Tool, tenant_id)).order_by(Tool.name))
    own = [row for row in rows if not row.definition_key.startswith("builtin:")]
    result.extend(await asyncio.to_thread(lambda: [_tool_target(row) for row in own]))
    skills = await db.scalars(
        select(Skill).where(visible(Skill, tenant_id)).order_by(Skill.name, Skill.id)
    )
    loaded = list(skills)
    result.extend(await asyncio.to_thread(lambda: [_skill_target(skill) for skill in loaded]))
    agents = await db.scalars(
        select(Agent).where(*_agents(tenant_id)).order_by(Agent.name, Agent.id)
    )
    result.extend(_agent_target(agent) for agent in agents)
    result.extend(_provider_target(entry) for entry in await catalog_tools(db, tenant_id))
    return [*result, *_builtins()]


async def _target(
    db: AsyncSession, tenant_id: uuid.UUID, key: str, *, lock: bool = True
) -> ToolPolicyTarget:
    """The one target ``key`` names; a key of another company is not found, like a typo."""
    kind, _, raw = key.partition(":")
    missing = NotFoundError(NOT_FOUND, "no such tool")
    if kind == "provider":
        if not is_key(key):
            raise ValidationError(
                INVALID, "공급자 도구 식별자를 확인해 주세요. 전체 길이는 120자 이내여야 합니다."
            )
        entry = await available_entry(db, tenant_id, key)
        if entry is None:
            raise missing
        return _provider_target(entry)
    if kind == "builtin":
        found = next((item for item in _builtins() if item.key == key), None)
        if found is None:
            raise missing
        return found
    try:
        row_id = uuid.UUID(raw)
    except ValueError:
        raise missing from None
    if key != f"{kind}:{row_id}":
        raise missing
    if kind == "mcp_server":
        server = await db.scalar(
            select(McpServer).where(McpServer.id == row_id, visible(McpServer, tenant_id))
        )
        if server is None:
            raise missing
        return ToolPolicyTarget(key=key, name=server.name, kind="mcp_server")
    if kind == "mcp":
        query = (
            select(McpTool, McpServer)
            .join(McpServer, McpServer.id == McpTool.server_id)
            .where(McpTool.id == row_id, visible(McpServer, tenant_id))
            .execution_options(populate_existing=True)
        )
        pair = (await db.execute(query.with_for_update() if lock else query)).first()
        if pair is None:
            raise missing
        tool, server = pair
        return _mcp_target(tool, server)
    if kind == "tool":
        tool_query = (
            select(Tool)
            .where(Tool.id == row_id, visible(Tool, tenant_id))
            .execution_options(populate_existing=True)
        )
        row = await db.scalar(tool_query.with_for_update() if lock else tool_query)
        if row is None or row.definition_key.startswith("builtin:"):
            raise missing
        return _tool_target(row)
    if kind == "skill":
        skill = await db.scalar(
            select(Skill)
            .where(Skill.id == row_id, visible(Skill, tenant_id))
            .with_for_update()
            .execution_options(populate_existing=True)
        )
        if skill is None:
            raise missing
        return await asyncio.to_thread(_skill_target, skill)
    if kind == "agent":
        agent = await db.scalar(select(Agent).where(Agent.id == row_id, *_agents(tenant_id)))
        if agent is None:
            raise missing
        return _agent_target(agent)
    raise missing


def dispatch_target(target: ToolPolicyTarget) -> bool:
    return target.kind in ("mcp_tool", "tool", "provider") or target.key in {
        "builtin:web_search",
        "builtin:web_scraper",
    }


async def stop_target(
    db: AsyncSession, tenant_id: uuid.UUID, key: str, *, lock: bool = True
) -> str:
    target = await _target(db, tenant_id, key, lock=lock)
    if not dispatch_target(target):
        raise NotFoundError(NOT_FOUND, "no such tool")
    return target.name


def _out(row: ResourcePolicy, *, stale: bool = False) -> ToolPolicyOut:
    return ToolPolicyOut(
        preapprove_tier3=row.preapprove_tier3 and not stale,
        preapproval_stale=stale,
        max_calls_per_minute=row.max_calls_per_minute,
        resource_key=row.resource_key,
        resource_name=row.resource_name,
        enabled=row.enabled,
        default_mode=row.default_mode,  # type: ignore[arg-type]
        allowed_modes=row.allowed_modes,  # type: ignore[arg-type]
        rule=row.rule,
        updated_at=row.updated_at,
    )


async def list_policies(db: AsyncSession, tenant_id: uuid.UUID) -> list[ToolPolicyOut]:
    rows = await db.scalars(
        select(ResourcePolicy)
        .where(ResourcePolicy.tenant_id == tenant_id, ResourcePolicy.org_id.is_(None))
        .order_by(ResourcePolicy.resource_name, ResourcePolicy.resource_key)
    )
    result: list[ToolPolicyOut] = []
    for row in rows:
        stale = False
        if row.preapprove_tier3:
            info = await current_tier(db, tenant_id, row.resource_key)
            stale = info is None or not info.allows(row.preapproved_fingerprint)
        result.append(_out(row, stale=stale))
    return result


def validated(payload: ToolPolicyUpdate) -> ToolPolicy:
    """The policy as a run will read it; raises 422 on anything a run would refuse."""
    allowed = list(dict.fromkeys(payload.allowed_modes)) if payload.allowed_modes else None
    default, rule = payload.default_mode, payload.rule
    if allowed is not None and default is None:
        if len(allowed) > 1:
            raise ValidationError(INVALID, "restricted modes need a default mode")
        default = allowed[0]
    if default == "when" or rule is not None:
        try:
            setting = ToolApprovalToolV1.model_validate({"mode": default, "rule": rule})
        except PydanticValidationError as exc:
            raise ValidationError(INVALID, "a when default has a rule over the args") from exc
        rule = setting.rule.model_dump(mode="json") if setting.rule else None
    try:
        return tool_policy_from_json(
            {
                "enabled": payload.enabled,
                "max_calls_per_minute": payload.max_calls_per_minute,
                "default_mode": default,
                "allowed_modes": allowed,
                "rule": rule,
            }
        )
    except InvalidToolRiskError as exc:
        raise ValidationError(INVALID, str(exc)) from exc


def warnings_for(target: ToolPolicyTarget, policy: ToolPolicy) -> list[ToolPolicyWarning]:
    """Allowed, but said out loud: a tool that changes things will run without asking."""
    if policy.enabled is False or policy.default_mode != "never":
        return []
    if target.kind == "agent" or (target.effective_tier == 3 and not policy.preapprove_tier3):
        return []
    if target.risk_level == ToolRiskLevel.READ_ONLY.value:
        return []
    return [ToolPolicyWarning(code="risky_without_asking", risk_level=target.risk_level)]


async def _row(db: AsyncSession, tenant_id: uuid.UUID, key: str) -> ResourcePolicy | None:
    return await db.scalar(
        select(ResourcePolicy).where(
            ResourcePolicy.tenant_id == tenant_id,
            ResourcePolicy.org_id.is_(None),
            ResourcePolicy.resource_key == key,
        )
    )


async def save(
    mutation: CompanyMutation, context: TenantAdminContext, key: str, payload: ToolPolicyUpdate
) -> ToolPolicySaved:
    db = mutation.db
    tenant: Tenant = await _company_admin(mutation, context)
    require_current_version(tenant.updated_at, mutation.expected_version)
    if payload.preapprove_tier3 and not can_preapprove(key):
        raise ValidationError(INVALID, "개별 도구와 스킬만 미리 허용할 수 있습니다.")
    target = await _target(db, tenant.id, key)
    if payload.max_calls_per_minute is not None and not dispatch_target(target):
        raise ValidationError(
            INVALID, "외부로 요청을 보내는 개별 도구만 호출 횟수를 제한할 수 있습니다."
        )
    policy = validated(payload)
    if payload.preapprove_tier3:
        require_fingerprint(payload.tool_fingerprint, target.tool_fingerprint)
        if target.effective_tier != 3:
            raise ValidationError(INVALID, "3등급 도구만 미리 허용할 수 있습니다.")
        policy = replace(
            policy, preapprove_tier3=True, preapproved_fingerprint=target.tool_fingerprint
        )
    row = await _row(db, tenant.id, key)
    before = guardrail_policy.row_policy(row).to_json() if row is not None else None
    was_preapproved = bool(row and row.preapprove_tier3)
    earlier_fingerprint = row.preapproved_fingerprint if row else None
    if policy.is_empty:
        if row is not None:
            await db.delete(row)
        after = None
    else:
        if row is None:
            existing = await guardrail_policy.tool_policies(db, tenant.id)
            if len(existing) >= MAX_TOOL_POLICIES:
                raise ValidationError(INVALID, f"at most {MAX_TOOL_POLICIES} tool policies")
            row = ResourcePolicy(tenant_id=tenant.id, org_id=None, resource_key=key)
            db.add(row)
        stored = policy.to_json()
        row.resource_name = target.name[:200]
        row.enabled = stored["enabled"]
        row.max_calls_per_minute = policy.max_calls_per_minute
        row.default_mode = stored["default_mode"]
        row.allowed_modes = stored["allowed_modes"]
        row.rule = stored["rule"]
        row.preapprove_tier3 = policy.preapprove_tier3
        row.preapproved_fingerprint = policy.preapproved_fingerprint
        row.updated_by = mutation.actor.id
        after = stored
    warnings = [] if after is None else warnings_for(target, policy)
    if was_preapproved or policy.preapprove_tier3:
        before = {
            **(before or {}),
            "preapprove_tier3": was_preapproved,
            "preapproved_fingerprint": earlier_fingerprint,
        }
        after = {
            **(after or {}),
            "preapprove_tier3": policy.preapprove_tier3,
            "preapproved_fingerprint": policy.preapproved_fingerprint,
        }
    if before != after:
        await _audit(
            db,
            mutation.request,
            mutation.actor,
            tenant.id,
            RESOURCE_POLICY_UPDATED,
            ("resource_policy", key, target.name),
            before,
            {**after, "warnings": [w.code for w in warnings]} if after is not None else None,
        )
    tenant.updated_at = bump_timestamp(tenant.updated_at)
    await db.flush()
    saved = None
    if not policy.is_empty and row is not None:
        await db.refresh(row)
        saved = _out(row)
    await db.commit()
    return ToolPolicySaved(policy=saved, warnings=warnings)


async def impact(
    db: AsyncSession, context: TenantAdminContext, key: str, payload: ToolPolicyUpdate
) -> ToolPolicyImpactOut:
    """The agent settings that stop applying if this policy is saved.

    A server policy reaches each of its tools unless the tool has its own row; a setting
    saved by name counts when it names this tool.
    """
    tenant_id = await _admin(db, context)
    target = await _target(db, tenant_id, key)
    policy = validated(payload)
    names: dict[str, str] = {key: target.name}
    if target.kind == "mcp_server":
        own = await guardrail_policy.tool_policies(db, tenant_id)
        tools = await db.scalars(
            select(McpTool).where(McpTool.server_id == uuid.UUID(key.partition(":")[2]))
        )
        names = {
            f"mcp:{tool.id}": tool.name
            for tool in tools
            if (found := own.get(f"mcp:{tool.id}")) is None
            or (found.enabled is None and found.allowed is None)
        }
    parts = target.kind in ("skill", "agent")
    by_name = {} if parts else {name: tool_key for tool_key, name in names.items()}
    hits: list[ToolPolicyImpactAgent] = []
    agents = await db.scalars(
        select(Agent)
        .where(
            Agent.tenant_id == tenant_id,
            Agent.runtime_profile == "standard",
            Agent.archived_at.is_(None),
            Agent.runtime_policy.is_not(None),
        )
        .order_by(Agent.name, Agent.id)
    )
    for agent in agents:
        try:
            approval = resolve_runtime_policy(agent.runtime_policy).effective.tool_approval
        except (PydanticValidationError, ValueError):
            continue
        settings = approval.tools if approval is not None else {}
        for named, setting in settings.items():
            tool_key = named if named in names else by_name.get(named)
            if tool_key is None:
                continue
            if policy.enabled is False:
                reason = "disabled"
            elif policy.allowed is not None and setting.mode not in policy.allowed:
                reason = "mode_not_allowed"
            else:
                continue
            hits.append(
                ToolPolicyImpactAgent(
                    id=agent.id,
                    name=agent.name,
                    tool_key=tool_key,
                    tool_name=names[tool_key],
                    mode=setting.mode,
                    reason=reason,
                )
            )
    return ToolPolicyImpactOut(
        agents=hits[:IMPACT_LIMIT], total=len(hits), warnings=warnings_for(target, policy)
    )
