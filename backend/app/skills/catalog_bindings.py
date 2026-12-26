"""Match declarations to local catalog rows, without attaching tools to agents."""

from __future__ import annotations

from typing import Any
from uuid import UUID

from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.approvals.tool_grants import runtime_name
from app.authz.org_context import OrgContext
from app.authz.registration_state import registered
from app.chat_gateway_origin import gateway_origin
from app.exceptions import AppError
from app.mcp import review
from app.models.installation_plan import SkillToolRequirement
from app.models.mcp_server import McpServer
from app.models.mcp_tool import McpTool
from app.models.skill import Skill
from app.models.tool import Tool
from app.schemas.tool_requirements import Requirement
from app.services import skill_requirements
from app.skills.moldy_metadata import ToolDependency, tool_dependencies
from app.tools.risk import ToolRiskLevel, risk_from_tool_config
from app.tools.tiers import mcp_level


async def _candidate(
    db: AsyncSession, ctx: OrgContext, dependency: ToolDependency
) -> Requirement | None:
    if dependency.mcp:
        spec = dependency.mcp
        tools = await db.execute(
            select(McpTool, McpServer)
            .join(McpServer, McpServer.id == McpTool.server_id)
            .where(
                McpServer.tenant_id == ctx.tenant_id,
                McpServer.org_id == ctx.org_id,
                McpServer.transport.in_(("streamable_http", "sse")),
                McpServer.status != "disabled",
                McpTool.name == spec.tool,
            )
        )
        matches = [
            (row, server)
            for row, server in tools
            if registered(server)
            and review.is_usable(row)
            and row.pending_definition is None
            and gateway_origin(server.url) == spec.origin
        ]
        if len(matches) != 1:
            return None
        remote, server = matches[0]
        kind, key, level = "mcp", remote.id, mcp_level(remote, server)
    else:
        found = list(
            await db.scalars(
                select(Tool)
                .where(
                    Tool.tenant_id == ctx.tenant_id,
                    Tool.org_id == ctx.org_id,
                    Tool.definition_key == dependency.definition_key,
                    Tool.enabled.is_(True),
                    Tool.registration_state == "approved",
                )
                .limit(2)
            )
        )
        if len(found) != 1:
            return None
        kind, key = "tool", found[0].id
        level = risk_from_tool_config({"definition_key": dependency.definition_key}).risk_level
    return Requirement(
        logical_key=dependency.key,
        target_id=key,
        kind=kind,
        required=dependency.required,
        exposure="skill",
        operations=["read"]
        if level == ToolRiskLevel.READ_ONLY
        else ["read", "write", "send", "delete"],
    )


async def _permitted_version(db: AsyncSession, ctx: OrgContext, value: Requirement) -> str | None:
    try:
        return await skill_requirements.requirement_version(db, ctx, value)
    except (AppError, HTTPException) as exc:
        status = exc.status if isinstance(exc, AppError) else exc.status_code
        if status not in (400, 403, 404, 409):
            raise
        return None


async def bind_declared_tools(db: AsyncSession, skill: Skill, user_id: UUID) -> None:
    dependencies = tool_dependencies(skill.execution_profile or {})
    if not dependencies or not skill.tenant_id or not skill.org_id or not skill.current_revision_id:
        return
    ctx = OrgContext(skill.org_id, skill.tenant_id, user_id)
    existing = {
        row.logical_key for row in await skill_requirements.rows(db, skill.current_revision_id)
    }
    for dep in dependencies:
        if dep.key in existing:
            continue
        target = await _candidate(db, ctx, dep)
        if target is None or not (version := await _permitted_version(db, ctx, target)):
            continue
        db.add(
            SkillToolRequirement(
                tenant_id=ctx.tenant_id,
                org_id=ctx.org_id,
                skill_revision_id=skill.current_revision_id,
                definition_digest=version,
                **target.model_dump(),
            )
        )
    await db.flush()


def _matches(dep: ToolDependency, cfg: dict[str, Any]) -> bool:
    if dep.mcp is not None:
        return (
            cfg.get("definition_key") == "mcp"
            and cfg.get("mcp_tool_name") == dep.mcp.tool
            and gateway_origin(cfg.get("mcp_server_url")) == dep.mcp.origin
        )
    return cfg.get("definition_key") == dep.definition_key


async def name_bindings(
    db: AsyncSession, ctx: OrgContext, skill: dict[str, Any], configs: list[dict[str, Any]]
) -> dict[str, str]:
    """Describe only links the active run already owns, under their one registered name."""
    profile = skill.get("execution_profile") or {}
    dependencies = tool_dependencies(profile)
    if not dependencies or not configs or not skill.get("revision_id"):
        return {}
    bound = {
        row.logical_key: (Requirement.model_validate(row), row.definition_digest)
        for row in await skill_requirements.rows(db, UUID(str(skill["revision_id"])))
        if row.tenant_id == ctx.tenant_id and row.org_id == ctx.org_id
    }
    legacy = {item for item in profile["tool_dependencies"] if isinstance(item, str)}
    names = {}
    for dep in dependencies:
        if dep.key in bound:
            target, digest = bound[dep.key]
        elif dep.key in legacy:
            found = await _candidate(db, ctx, dep)
            if not found or not (current := await _permitted_version(db, ctx, found)):
                continue
            target, digest = found, current
        else:
            continue
        if (target.kind == "mcp") != (dep.mcp is not None):
            continue
        id_field = "mcp_tool_id" if dep.mcp else "tool_id"
        for cfg in configs:
            if str(cfg.get(id_field)) != str(target.target_id) or not _matches(dep, cfg):
                continue
            pin = cfg.get("execution_definition")
            if pin:
                if tuple(pin[:3]) != (target.kind, str(target.target_id), digest):
                    continue
            elif await _permitted_version(db, ctx, target) != digest:
                continue
            names[dep.key] = runtime_name(cfg)
            break
    return names
