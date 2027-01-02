"""Match declarations to local catalog rows, without attaching tools to agents."""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from typing import Any
from uuid import UUID

from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import joinedload

from app.approvals.tool_grants import runtime_name
from app.authz.org_context import OrgContext
from app.authz.registration_state import registered
from app.authz.service import AuthzService
from app.chat_gateway_origin import gateway_origin
from app.credentials.connection_requirements import builtin_substitute, substitute_tools
from app.exceptions import AppError
from app.guardrails.policy import resolve_tool_risk
from app.guardrails.tool_risk import config_blocked
from app.mcp import review
from app.models.agent import AGENT_RUNTIME_PROFILE_STANDARD
from app.models.installation_plan import SkillToolRequirement
from app.models.mcp_server import McpServer
from app.models.mcp_tool import AgentMcpToolLink, McpTool
from app.models.skill import Skill
from app.models.tool import Tool
from app.schemas.tool_requirements import DeclaredTool, Requirement
from app.services import mcp_service, skill_requirements, tool_service
from app.skills.moldy_metadata import McpDependency, ToolDependency, tool_dependencies
from app.tools.risk import ToolRiskLevel, risk_from_tool_config
from app.tools.tiers import mcp_level, mcp_tier, tool_tier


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


def _owned(dep: ToolDependency, configs: list[dict[str, Any]]) -> dict[str, dict[str, Any]]:
    id_field = "mcp_tool_id" if dep.mcp else "tool_id"
    return {str(c[id_field]): c for c in configs if c.get(id_field) and _matches(dep, c)}


def _by_type_alone(profile: dict[str, Any]) -> set[str]:
    return {item for item in profile["tool_dependencies"] if isinstance(item, str)}


async def _saved(
    db: AsyncSession, ctx: OrgContext, revision: UUID | None
) -> dict[str, tuple[Requirement, str]]:
    return {
        row.logical_key: (Requirement.model_validate(row), row.definition_digest)
        for row in await skill_requirements.rows(db, revision)
        if row.tenant_id == ctx.tenant_id and row.org_id == ctx.org_id
    }


async def _answers(
    db: AsyncSession,
    ctx: OrgContext,
    profile: dict[str, Any],
    saved: dict[str, tuple[Requirement, str]],
    configs: list[dict[str, Any]],
) -> dict[str, dict[str, Any]]:
    """The run's own tool for each declaration that has exactly one.

    A search tool is declared by its type alone, so the only one of that type in the run
    answers it however many the organization has. A tool saved for the skill keeps the
    definition it was saved with. The run's pin proves that its caller may use the tool.
    """
    legacy = _by_type_alone(profile)
    found = {}
    for dep in tool_dependencies(profile):
        owned = _owned(dep, configs)
        target, digest = saved.get(dep.key, (None, None))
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
            found[dep.key] = cfg
    return found


def tool_config(tool: Tool) -> dict[str, Any]:
    """A registered tool as a run describes it to the company's policy."""
    return {
        "tool_id": str(tool.id),
        "definition_key": tool.definition_key,
        **tool_tier(tool).config(),
    }


def mcp_config(tool: McpTool, server: McpServer) -> dict[str, Any]:
    """A server's tool as a run describes it to the company's policy."""
    return {
        "mcp_tool_id": str(tool.id),
        "definition_key": "mcp",
        "mcp_tool_name": tool.name,
        "description": tool.description,
        "mcp_server_id": str(server.id),
        "mcp_server_url": server.url,
        "mcp_approved_definition": review.runtime_definition(tool),
        **mcp_tier(tool, server).config(),
    }


def stand_ins(
    left_out: list[dict[str, Any]], links: Sequence[AgentMcpToolLink]
) -> list[dict[str, Any]]:
    """The ``left_out`` tools that the model still sees, and that ask for their connection."""
    own = [tool for item in left_out if (tool := builtin_substitute(item))]
    remote = {tool["mcp_tool_id"]: tool for item in left_out for tool in substitute_tools(item)}
    return own + [
        {**mcp_config(link.mcp_tool, link.mcp_tool.server), **offer}
        for link in links
        if (offer := remote.get(str(link.mcp_tool_id)))
    ]


async def without_blocked(
    db: AsyncSession, ctx: OrgContext, runtime_profile: str, configs: list[dict[str, Any]]
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """The tools a run keeps, then the ones the company's policy hides from its model."""
    company = await resolve_tool_risk(db, ctx.tenant_id, runtime_profile)
    kept: list[dict[str, Any]] = []
    blocked: list[dict[str, Any]] = []
    for config in configs:
        (blocked if config_blocked(company, config) else kept).append(config)
    return kept, blocked


async def left_on(db: AsyncSession, ctx: OrgContext, rows: list[Requirement]) -> list[Requirement]:
    """``rows`` without the tools the company's policy would hide from every run."""
    if not rows:
        return []
    ids = [row.target_id for row in rows]
    remote = select(McpTool).where(McpTool.id.in_(ids)).options(joinedload(McpTool.server))
    configs = [
        *map(tool_config, await db.scalars(select(Tool).where(Tool.id.in_(ids)))),
        *(mcp_config(tool, tool.server) for tool in await db.scalars(remote)),
    ]
    kept, _ = await without_blocked(db, ctx, AGENT_RUNTIME_PROFILE_STANDARD, configs)
    usable = {config.get("mcp_tool_id") or config["tool_id"] for config in kept}
    return [row for row in rows if str(row.target_id) in usable]


async def name_bindings(
    db: AsyncSession, ctx: OrgContext, skill: dict[str, Any], configs: list[dict[str, Any]]
) -> dict[str, str]:
    """Describe only links the active run already owns, under their one registered name."""
    profile = skill.get("execution_profile") or {}
    if not tool_dependencies(profile) or not configs:
        return {}
    revision = skill.get("revision_id")
    saved = await _saved(db, ctx, UUID(str(revision)) if revision else None)
    answers = await _answers(db, ctx, profile, saved, configs)
    return {key: runtime_name(cfg) for key, cfg in answers.items()}


@dataclass(frozen=True, slots=True)
class Unanswered:
    """A tool a skill cannot do without that no run of its agent gives it."""

    dependency: ToolDependency
    attach: bool
    """Attaching a tool to the agent answers it. Otherwise the skill has to choose one."""
    target: Requirement | None = None
    digest: str | None = None
    """What the skill already chose, and its definition at that time."""
    blocked: bool = False
    """The agent has the tool and the company turned it off, so there is nothing to attach."""


async def unanswered_tools(
    db: AsyncSession,
    ctx: OrgContext,
    skill: Skill,
    usable: list[dict[str, Any]],
    unusable: list[dict[str, Any]],
    blocked: list[dict[str, Any]],
) -> list[Unanswered]:
    """The declarations ``name_bindings`` leaves empty for the agent's linked tools.

    A linked tool that cannot be used is not reported here: it says so itself."""
    profile = skill.execution_profile or {}
    try:
        needed = [dep for dep in tool_dependencies(profile) if dep.required]
    except ValueError:
        return []
    if not needed:
        return []
    saved = await _saved(db, ctx, skill.current_revision_id)
    answered = await _answers(db, ctx, profile, saved, usable)
    legacy = _by_type_alone(profile)
    found = []
    for dep in needed:
        if dep.key in answered or _owned(dep, unusable):
            continue
        owned, off = _owned(dep, usable), _owned(dep, blocked)
        if dep.key in legacy:
            turned_off = bool(off) and not owned
            attach = not owned and not turned_off
            found.append(Unanswered(dep, attach, blocked=turned_off))
            continue
        target, digest = saved.get(dep.key, (None, None))
        if target is not None and str(target.target_id) in off:
            found.append(Unanswered(dep, attach=False, blocked=True))
            continue
        attach = (
            target is not None
            and (target.kind == "mcp") == (dep.mcp is not None)
            and str(target.target_id) not in owned
        )
        found.append(Unanswered(dep, attach, target, digest))
    return found


async def attachable_tools(
    db: AsyncSession, ctx: OrgContext, gap: Unanswered, authz: AuthzService
) -> list[Requirement] | None:
    """The tools this caller may attach to fill ``gap``; ``None`` when attaching cannot."""
    if not gap.attach:
        return None
    if gap.target is not None:
        same = await _permitted_version(db, ctx, gap.target) == gap.digest
        return [gap.target] if same else None
    rows = await _local_tools(db, ctx, gap.dependency, authz)
    return [row for row in rows if await _permitted_version(db, ctx, row)]


async def _local_tools(
    db: AsyncSession, ctx: OrgContext, dep: ToolDependency, authz: AuthzService
) -> list[Requirement]:
    tools = await tool_service.list_tools(
        db, ctx, definition_key=dep.definition_key, enabled=True, authz=authz
    )
    return [_requirement(dep, tool.id, _tool_level(dep)) for tool in tools if registered(tool)]


async def matching_tools(
    db: AsyncSession, ctx: OrgContext, dependencies: Iterable[ToolDependency], authz: AuthzService
) -> list[tuple[ToolDependency, list[Requirement]]]:
    """Each declaration with every tool that answers it among those this caller may use."""
    wanted = tuple(dependencies)
    remote = (
        await mcp_service.list_all_tools(db, ctx, authz=authz)
        if any(dep.mcp for dep in wanted)
        else []
    )
    found = []
    for dep in wanted:
        if dep.mcp:
            rows = [
                _requirement(dep, tool.id, mcp_level(tool, tool.server))
                for tool, _ in remote
                if _serves(dep.mcp, tool, tool.server)
            ]
        else:
            rows = await _local_tools(db, ctx, dep, authz)
        found.append((dep, rows))
    return found


async def declared_tools(
    db: AsyncSession,
    ctx: OrgContext,
    skill: Skill,
    authz: AuthzService,
    chosen: list[Requirement],
) -> tuple[list[DeclaredTool], list[UUID]]:
    """Every declaration with the rows its editor may save for it, as installation writes them,
    and the tools the company turned off among those and the ``chosen`` ones."""
    try:
        matching = await matching_tools(
            db, ctx, tool_dependencies(skill.execution_profile or {}), authz
        )
    except ValueError:
        matching = []
    every = [*chosen, *(row for _, rows in matching for row in rows)]
    usable = {row.target_id for row in await left_on(db, ctx, every)}
    declared = []
    for dep, rows in matching:
        candidates = [row for row in rows if row.target_id in usable]
        blocked = bool(rows) and not candidates
        declared.append(DeclaredTool(**dep.model_dump(), candidates=candidates, blocked=blocked))
    return declared, list({row.target_id for row in every} - usable)
