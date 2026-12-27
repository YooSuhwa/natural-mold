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
from app.authz.service import AuthzService
from app.chat_gateway_origin import gateway_origin
from app.exceptions import AppError
from app.mcp import review
from app.models.installation_plan import SkillToolRequirement
from app.models.mcp_server import McpServer
from app.models.mcp_tool import McpTool
from app.models.skill import Skill
from app.models.tool import Tool
from app.schemas.tool_requirements import DeclaredTool, Requirement
from app.services import mcp_service, skill_requirements, tool_service
from app.skills.moldy_metadata import McpDependency, ToolDependency, tool_dependencies
from app.tools.risk import ToolRiskLevel, risk_from_tool_config
from app.tools.tiers import mcp_level


def _requirement(dep: ToolDependency, target_id: UUID, level: ToolRiskLevel) -> Requirement:
    return Requirement(
        logical_key=dep.key,
        target_id=target_id,
        kind="mcp" if dep.mcp else "tool",
        required=dep.required,
        exposure="skill",
        operations=["read"]
        if level == ToolRiskLevel.READ_ONLY
        else ["read", "write", "send", "delete"],
    )


def _tool_level(dep: ToolDependency) -> ToolRiskLevel:
    return risk_from_tool_config({"definition_key": dep.definition_key}).risk_level


def _serves(spec: McpDependency, tool: McpTool, server: McpServer) -> bool:
    return (
        tool.name == spec.tool
        and review.is_usable(tool)
        and tool.pending_definition is None
        and gateway_origin(server.url) == spec.origin
    )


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
            if registered(server) and _serves(spec, row, server)
        ]
        if len(matches) != 1:
            return None
        remote, server = matches[0]
        return _requirement(dependency, remote.id, mcp_level(remote, server))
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
    return _requirement(dependency, found[0].id, _tool_level(dependency))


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
    """Describe only links the active run already owns, under their one registered name.

    A search tool is declared by its type alone, so the only one of that type in the run
    answers it however many the organization has. A tool saved for the skill keeps the
    definition it was saved with. The run's pin proves that its caller may use the tool.
    """
    profile = skill.get("execution_profile") or {}
    dependencies = tool_dependencies(profile)
    if not dependencies or not configs:
        return {}
    revision = skill.get("revision_id")
    bound = {
        row.logical_key: (Requirement.model_validate(row), row.definition_digest)
        for row in await skill_requirements.rows(db, UUID(str(revision)) if revision else None)
        if row.tenant_id == ctx.tenant_id and row.org_id == ctx.org_id
    }
    legacy = {item for item in profile["tool_dependencies"] if isinstance(item, str)}
    names = {}
    for dep in dependencies:
        id_field = "mcp_tool_id" if dep.mcp else "tool_id"
        owned = {str(c[id_field]): c for c in configs if c.get(id_field) and _matches(dep, c)}
        target, digest = bound.get(dep.key, (None, None))
        by_type = dep.key in legacy and (target is None or str(target.target_id) not in owned)
        if by_type and len(owned) == 1:
            target = _requirement(dep, UUID(next(iter(owned))), _tool_level(dep))
        if target is None or (target.kind == "mcp") != (dep.mcp is not None):
            continue
        cfg = owned.get(str(target.target_id))
        if cfg is None:
            continue
        pin = cfg.get("execution_definition")
        current = pin[2] if pin else await _permitted_version(db, ctx, target)
        if current is not None and (by_type or current == digest):
            names[dep.key] = runtime_name(cfg)
    return names


async def declared_tools(
    db: AsyncSession, ctx: OrgContext, skill: Skill, authz: AuthzService
) -> list[DeclaredTool]:
    """Every declaration with the rows its editor may save for it, as installation writes them."""
    try:
        dependencies = tool_dependencies(skill.execution_profile or {})
    except ValueError:
        return []
    remote = (
        await mcp_service.list_all_tools(db, ctx, authz=authz)
        if any(dep.mcp for dep in dependencies)
        else []
    )
    declared = []
    for dep in dependencies:
        if dep.mcp:
            rows = [
                _requirement(dep, tool.id, mcp_level(tool, tool.server))
                for tool, _ in remote
                if _serves(dep.mcp, tool, tool.server)
            ]
        else:
            tools = await tool_service.list_tools(
                db, ctx, definition_key=dep.definition_key, enabled=True, authz=authz
            )
            rows = [_requirement(dep, t.id, _tool_level(dep)) for t in tools if registered(t)]
        declared.append(DeclaredTool(**dep.model_dump(), candidates=rows))
    return declared
