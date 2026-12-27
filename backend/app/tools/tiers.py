"""Risk tiers and the definition an administrator actually reviewed."""

from __future__ import annotations

import asyncio
import hashlib
import json
import re
from collections.abc import Mapping
from dataclasses import dataclass, replace
from typing import Any
from uuid import UUID

from sqlalchemy import and_, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.mcp.review import Definition, fingerprint
from app.models.agent import Agent
from app.models.mcp_server import McpServer
from app.models.mcp_tool import McpTool
from app.models.skill import Skill
from app.models.tool import Tool
from app.skills.package_hash import PackageHashError, compute_package_tree_hash
from app.storage.paths import resolve_company_data_path
from app.tools.keys import (
    BACKGROUND_DELEGATION_TOOLS,
    DELEGATION_TOOL,
    SKILL_TOOL,
    ToolRef,
    agent_ref,
)
from app.tools.registry import registry
from app.tools.risk import ToolRiskLevel, mcp_tool_risk, risk_from_tool_config

_LEVELS = {
    ToolRiskLevel.READ_ONLY: 0,
    ToolRiskLevel.WRITE_INTERNAL: 1,
    ToolRiskLevel.EXTERNAL_MUTATION: 2,
    ToolRiskLevel.CODE_EXECUTION: 3,
    ToolRiskLevel.UNKNOWN: 3,
}
_BUILTINS = {
    "web_search": 0,
    "web_scraper": 0,
    "current_datetime": 0,
    "resolve_relative_date": 0,
    "calculator": 0,
    "e2e_scripted_search": 0,
    "e2e_ui_data_demo": 0,
    "export_saved_pdf": 1,
    "write_file": 1,
    "edit_file": 1,
    "execute": 3,
    SKILL_TOOL: 3,
}
_GROUPS = {SKILL_TOOL, DELEGATION_TOOL, *BACKGROUND_DELEGATION_TOOLS}
_HIGH = re.compile(
    r"\b(?:pay|payment|payments|purchase|checkout|charge|refund|transfer|remit|send|"
    r"publish|share|broadcast|sendmail|postmessage|post (?:message|comment|tweet)|"
    r"delete|remove|erase|purge|destroy|drop|grant|invite|chmod|revoke|assign role|authorize|"
    r"execute|eval|run (?:code|script|command))\b|"
    r"결제|송금|환불|구매|지불|발송|전송|보내기|게시|공개|발행|삭제|제거|권한\s*(?:부여|변경)|초대"
)
_BULK = re.compile(
    r"\b(?:bulk|export|download|batch|(?:read|fetch|get|list) all)\b|"
    r"대량|일괄|다운로드|내려받|내보내|전체\s*조회"
)


@dataclass(frozen=True, slots=True)
class TierInfo:
    base_tier: int
    risk_tier: int | None
    effective_tier: int
    tool_fingerprint: str

    def config(self) -> dict[str, Any]:
        return {"effective_tier": self.effective_tier, "tool_fingerprint": self.tool_fingerprint}

    def allows(self, saved: str | None) -> bool:
        return bool(self.effective_tier == 3 and saved and self.tool_fingerprint == saved)


@dataclass(frozen=True, slots=True)
class TierApproval:
    info: TierInfo
    preapproved: bool
    requires_approval: bool
    blocked: bool
    unscheduled: bool = False


def _hash(*values: object) -> str:
    data = json.dumps(
        values, sort_keys=True, separators=(",", ":"), ensure_ascii=False, default=str
    )
    return hashlib.sha256(data.encode()).hexdigest()


def base_tier(
    level: ToolRiskLevel,
    name: str,
    *,
    description: str | None = None,
    annotations: Mapping[str, Any] | None = None,
) -> int:
    """Source metadata may raise the level assigned by the trusted registry."""
    floor = _LEVELS.get(level, 3)
    if floor == 3 or (annotations or {}).get("destructiveHint") is True:
        return 3
    if name == "google_chat_message":
        return 3
    label = re.sub(r"(?<=[a-z])(?=[A-Z])", " ", f"{name} {description or ''}")
    words = re.sub(r"[\W_]+", " ", label.casefold())
    if _HIGH.search(words):
        return 3
    return 2 if _BULK.search(words) else floor


def _instance(tool: Tool | McpTool, base: int, digest: str, shared: bool) -> TierInfo:
    saved = None if shared else tool.risk_tier
    applied = base
    if saved is not None and (saved >= base or tool.risk_tier_fingerprint == digest):
        applied = saved
    return TierInfo(base, saved, applied, digest)


def builtin_tier(name: str) -> TierInfo:
    name = name.removeprefix("builtin:")
    base = 1 if name.startswith("workflow_") else _BUILTINS.get(name, 3)
    return TierInfo(base, None, base, _hash("builtin", name, 1, base))


def tool_tier(tool: Tool) -> TierInfo:
    key = tool.definition_key
    if key.startswith("builtin:"):
        return builtin_tier(key)
    definition = registry.get(key)
    level = risk_from_tool_config({"definition_key": key}).risk_level
    base = max(
        base_tier(level, key),
        base_tier(level, tool.name, description=tool.description),
    )
    if key == "http_request" and str((tool.parameters or {}).get("method")).upper() == "DELETE":
        base = 3
    digest = _hash(
        "tool",
        tool.id,
        key,
        definition.serialize() if definition else None,
        tool.name,
        tool.description,
        tool.parameters,
        base,
    )
    return _instance(tool, base, digest, tool.is_system)


def mcp_level(tool: McpTool, server: McpServer) -> ToolRiskLevel:
    return mcp_tool_risk(tool.name, config={"url": server.url, "name": tool.name}).risk_level


def mcp_tier(tool: McpTool, server: McpServer) -> TierInfo:
    base = base_tier(
        mcp_level(tool, server),
        tool.name,
        description=tool.description,
        annotations=tool.annotations_json,
    )
    digest = _hash(
        "mcp",
        fingerprint(tool.name, Definition.from_row(tool), server.url),
        server.transport,
        tool.pending_fingerprint,
        base,
    )
    return _instance(tool, base, digest, server.is_system)


def skill_tier(skill: Skill, *, verify_files: bool = True) -> TierInfo:
    actual = skill.content_hash
    if verify_files:
        if not skill.storage_path:
            return TierInfo(3, None, 3, "")
        try:
            root = resolve_company_data_path(skill.storage_path, skill.tenant_id)
            actual = (
                compute_package_tree_hash(root)
                if skill.kind == "package"
                else hashlib.sha256(root.read_bytes()).hexdigest()
            )
        except (OSError, ValueError, PackageHashError):
            return TierInfo(3, None, 3, "")
    digest = _hash(
        "skill",
        skill.id,
        skill.name,
        skill.slug,
        skill.version,
        skill.kind,
        skill.storage_path,
        skill.content_hash,
        (skill.description, skill.execution_profile, skill.credential_requirements)
        if verify_files
        else None,
        actual,
    )
    return TierInfo(3, None, 3, digest)


def can_preapprove(key: str) -> bool:
    kind, _, item = key.partition(":")
    return bool(item) and (
        kind in {"tool", "mcp", "skill", "provider"} or (kind == "builtin" and item not in _GROUPS)
    )


def visible(model: Any, tenant_id: UUID) -> Any:
    return or_(
        model.tenant_id == tenant_id,
        and_(model.is_system.is_(True), model.tenant_id.is_(None)),
    )


async def _resource(
    db: AsyncSession, tenant_id: UUID, resource_key: str
) -> tuple[TierInfo, ToolRef, ToolRiskLevel] | None:
    kind, _, item = resource_key.partition(":")
    if kind == "provider":
        from app.tool_gateway.provider_catalog import available_entry

        entry = await available_entry(db, tenant_id, resource_key)
        return (entry.info, entry.ref, entry.level) if entry else None
    if kind == "builtin":
        info = builtin_tier(item)
        level = (
            ToolRiskLevel.READ_ONLY,
            ToolRiskLevel.WRITE_INTERNAL,
            ToolRiskLevel.EXTERNAL_MUTATION,
            ToolRiskLevel.CODE_EXECUTION,
        )[info.base_tier]
        return info, ToolRef(resource_key, item), level
    try:
        resource_id = UUID(item)
    except ValueError:
        return None
    if kind == "agent":
        child = (
            await db.execute(
                select(Agent.name, Agent.updated_at).where(
                    Agent.id == resource_id,
                    Agent.tenant_id == tenant_id,
                    Agent.status == "active",
                    Agent.archived_at.is_(None),
                )
            )
        ).one_or_none()
        if child:
            delegated = builtin_tier(DELEGATION_TOOL)
            info = replace(
                delegated,
                tool_fingerprint=_hash(
                    delegated.tool_fingerprint, resource_id, child.name, child.updated_at
                ),
            )
            return info, agent_ref(resource_id, child.name), ToolRiskLevel.UNKNOWN
    if kind == "tool":
        row = await db.scalar(
            select(Tool)
            .where(Tool.id == resource_id, visible(Tool, tenant_id))
            .execution_options(populate_existing=True)
        )
        if row is not None:
            level = risk_from_tool_config({"definition_key": row.definition_key}).risk_level
            return tool_tier(row), ToolRef(resource_key, row.name), level
    if kind == "mcp":
        pair = (
            await db.execute(
                select(McpTool, McpServer)
                .join(McpServer, McpServer.id == McpTool.server_id)
                .where(McpTool.id == resource_id, visible(McpServer, tenant_id))
                .execution_options(populate_existing=True)
            )
        ).one_or_none()
        if pair:
            tool, server = pair
            ref = ToolRef(resource_key, tool.name, f"mcp_server:{server.id}")
            return mcp_tier(tool, server), ref, mcp_level(tool, server)
    if kind == "skill":
        skill = await db.scalar(
            select(Skill)
            .where(Skill.id == resource_id, visible(Skill, tenant_id))
            .execution_options(populate_existing=True)
        )
        if skill:
            ref = ToolRef(resource_key, skill.name, f"builtin:{SKILL_TOOL}")
            return await asyncio.to_thread(skill_tier, skill), ref, ToolRiskLevel.CODE_EXECUTION
    return None


async def current_tier(db: AsyncSession, tenant_id: UUID, resource_key: str) -> TierInfo | None:
    found = await _resource(db, tenant_id, resource_key)
    return found[0] if found else None


def tier_for(ref: ToolRef, level: ToolRiskLevel) -> int:
    if ref.effective_tier is not None:
        return (
            ref.effective_tier
            if type(ref.effective_tier) is int and 0 <= ref.effective_tier <= 3
            else 3
        )
    if ref.key.startswith("skill:") or ref.key == f"builtin:{SKILL_TOOL}":
        return 3
    if ref.key.startswith(("mcp:", "tool:", "provider:")):
        return base_tier(level, ref.name)
    return _LEVELS.get(level, 3)


def policy_level(ref: ToolRef, level: ToolRiskLevel | str) -> ToolRiskLevel:
    """Use the assigned tier for approval and keep 3's original operation for blocks."""
    try:
        original = ToolRiskLevel(level)
    except ValueError:
        original = ToolRiskLevel.UNKNOWN
    return (
        ToolRiskLevel.READ_ONLY,
        ToolRiskLevel.WRITE_INTERNAL,
        ToolRiskLevel.EXTERNAL_MUTATION,
        original,
    )[tier_for(ref, original)]


def matches_preapproval(ref: ToolRef, saved: str | None) -> bool:
    if not saved or not can_preapprove(ref.key):
        return False
    if ref.key.startswith("builtin:"):
        return builtin_tier(ref.key).allows(saved)
    if ref.key.startswith("skill:") and ref.tool_fingerprint is None:
        return True
    return ref.tool_fingerprint == saved


async def current_approval(
    db: AsyncSession,
    tenant_id: UUID,
    resource_key: str,
    *,
    arguments: Mapping[str, Any] | None = None,
    call_id: str | None = None,
) -> TierApproval | None:
    """Recheck both the actual resource and company rules at the dispatch boundary.

    A call made by an agent (``call_id``) keeps the rules of its run; any other call has only
    the company's."""
    from app.approvals.tool_modes import decide
    from app.guardrails.policy import tool_risk_from_settings
    from app.models.organization import Tenant
    from app.tool_gateway.run_approval import run_approval

    found = await _resource(db, tenant_id, resource_key)
    if found is None:
        return None
    info, ref, level = found
    ref = replace(ref, effective_tier=info.effective_tier, tool_fingerprint=info.tool_fingerprint)
    tenant = (await db.execute(select(Tenant.settings).where(Tenant.id == tenant_id))).one_or_none()
    if tenant is None:
        return None
    settings = tenant[0]
    policy = await tool_risk_from_settings(
        db, tenant_id, settings, resource_key=(ref.key, ref.server) if ref.server else ref.key
    )
    run = run_approval(call_id)
    decision = (run.decide(ref, level, policy) if run else None) or decide(
        ref, level, "chat", settings=None, company=policy
    )
    result = decision.for_arguments(arguments) if arguments is not None else decision.kind
    own = policy.tools.get(ref.key) if policy else None
    preapproved = bool(
        own
        and own.preapprove_tier3
        and can_preapprove(ref.key)
        and info.allows(own.preapproved_fingerprint)
    )
    return TierApproval(
        info,
        preapproved,
        requires_approval=result != "auto",
        blocked=result == "hidden",
        unscheduled=decision.layer == "tier3_unscheduled",
    )
