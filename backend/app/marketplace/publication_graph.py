"""Build a portable graph without publishing local resource or account IDs."""

from __future__ import annotations

from collections import deque
from typing import Any, Literal
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.authz.catalog_version_scope import load_item_version
from app.authz.org_context import OrgContext
from app.authz.tool_definitions import DefinitionPin
from app.config import settings
from app.exceptions import AppError
from app.marketplace.dependency_plans import (
    Edge,
    Manifest,
    Node,
    conflict,
    inspect_paths,
    needs_evidence,
)
from app.models.agent import Agent
from app.models.installation_plan import SkillToolRequirement
from app.models.marketplace import MarketplaceItem
from app.models.skill import AgentSkillLink, Skill
from app.schemas.tool_requirements import Requirement
from app.services.dependency_graph import check_children
from app.services.execution_contract.identity import digest
from app.services.skill_requirements import _version, rows
from app.tools.risk import ToolRiskLevel, risk_from_tool_config


def _direct_tool(ctx: OrgContext, kind: str, target: Any) -> tuple[str, tuple[str, ...]]:
    if kind == "mcp":
        pin = DefinitionPin.mcp(ctx.tenant_id, target, target.server, True)
        risk = risk_from_tool_config(
            {
                "definition_key": "mcp",
                "name": target.name,
                "mcp_server_url": target.server.url,
                "mcp_tool_metadata": target.annotations_json,
            }
        )
    else:
        pin = DefinitionPin.function(ctx.tenant_id, target, True)
        risk = risk_from_tool_config({"definition_key": target.definition_key})
    if risk.risk_level == ToolRiskLevel.READ_ONLY:
        return pin.version, ("read",)
    if risk.risk_level == ToolRiskLevel.WRITE_INTERNAL:
        return pin.version, ("read", "write")
    # Never present an unclassified remote operation as read-only.
    return pin.version, ("read", "write", "send", "delete")


def _stopped() -> AppError:
    return AppError(
        code="installation_v2_disabled",
        status=409,
        message="연결 검사가 필요한 버전은 지금 게시할 수 없습니다.",
    )


async def portable_graph(
    db: AsyncSession,
    kind: Literal["skill", "agent"],
    source: Any,
    content_hash: str,
    item: MarketplaceItem,
) -> dict | None:
    if not settings.tool_installation_v2 and item.latest_version_id:
        previous = await load_item_version(db, item.id, item.latest_version_id)
        if previous is None or needs_evidence(previous.payload):
            raise _stopped()
    return await build_graph(db, kind, source, content_hash)


async def build_graph(
    db: AsyncSession, kind: Literal["skill", "agent"], source: Any, content_hash: str
) -> dict | None:
    from app.marketplace.agent_spec import _load_agent

    ctx = OrgContext(user_id=source.user_id, tenant_id=source.tenant_id, org_id=source.org_id)
    if kind == "agent":
        reachable = await check_children(
            db, ctx, source.id, [link.sub_agent_id for link in source.sub_agent_links]
        )
        if not settings.tool_installation_v2:
            # A nested v2 skill still requires intake, even when new v2 publishing is off.
            required_revision = await db.scalar(
                select(SkillToolRequirement.skill_revision_id)
                .join(Skill, Skill.current_revision_id == SkillToolRequirement.skill_revision_id)
                .join(AgentSkillLink, AgentSkillLink.skill_id == Skill.id)
                .join(Agent, Agent.id == AgentSkillLink.agent_id)
                .where(
                    Agent.tenant_id == ctx.tenant_id,
                    Agent.org_id == ctx.org_id,
                    Agent.id.in_(reachable),
                )
                .limit(1)
            )
            if required_revision is not None:
                raise _stopped()
            return None
    nodes = [Node(logical_key="root", kind=kind, version=digest(content_hash))]
    edges: list[Edge] = []
    # Aliases live only during this publication. Two resources with the same name
    # are unrelated. One shared resource can be reached under different scopes.
    aliases: dict[tuple[str, UUID, str], str] = {}
    keys = {"root"}
    queue: deque[tuple[str, Agent | Skill]] = deque([("root", source)])

    def link(
        parent: str,
        name: str,
        category: str,
        target_id: UUID,
        version: str,
        required: bool,
        operations: tuple[str, ...],
    ) -> str | None:
        if len(edges) >= 512:
            raise conflict()
        identity = category, target_id, version
        key = aliases.get(identity)
        fresh = key is None or any(e.parent == parent and e.child == key for e in edges)
        if fresh:
            if len(nodes) >= 256:
                raise conflict()
            key = name
            if len(key) > 80 or key in keys:
                key = f"{category}.{digest([parent, name, len(nodes)])[:32]}"
            if key in keys:
                raise conflict()
            keys.add(key)
            aliases.setdefault(identity, key)
            nodes.append(
                Node.model_validate({"logical_key": key, "kind": category, "version": version})
            )
        edges.append(
            Edge.model_validate(
                {"parent": parent, "child": key, "required": required, "operations": operations}
            )
        )
        return key if fresh else None

    while queue:
        parent, current = queue.popleft()
        if isinstance(current, Skill):
            for row in await rows(db, current.current_revision_id):
                if not settings.tool_installation_v2:
                    raise _stopped()
                if (row.tenant_id, row.org_id) != (ctx.tenant_id, ctx.org_id):
                    raise conflict()
                requirement = Requirement.model_validate(row)
                if await _version(db, ctx, requirement) != row.definition_digest:
                    raise conflict()
                name = row.logical_key if parent == "root" else parent + "." + row.logical_key
                link(
                    parent,
                    name,
                    row.kind,
                    row.target_id,
                    row.definition_digest,
                    row.required,
                    tuple(row.operations),
                )
            continue
        for category, links in (
            ("skill", current.skill_links),
            ("mcp", current.mcp_tool_links),
            ("tool", current.tool_links),
            ("agent", current.sub_agent_links),
        ):
            for i, edge in enumerate(links):
                target = getattr(
                    edge, {"mcp": "mcp_tool", "agent": "sub_agent"}.get(category, category)
                )
                if target is None or edge.link_status != "active":
                    raise conflict()
                if category in ("agent", "skill"):
                    version = digest(
                        [
                            category,
                            target.name,
                            str(target.updated_at),
                            getattr(target, "content_hash", None),
                            str(getattr(target, "current_revision_id", None)),
                        ]
                    )
                    operations = ("delegate",) if category == "agent" else ("read",)
                else:
                    version, operations = _direct_tool(ctx, category, target)
                name = f"{category}.{i}" if parent == "root" else f"{parent}.{category}.{i}"
                key = link(parent, name, category, target.id, version, edge.required, operations)
                if key and category == "agent":
                    child = await _load_agent(db, agent_id=target.id, context=ctx)
                    if child.archived_at is not None:
                        raise conflict()
                    queue.append((key, child))
                elif key and category == "skill":
                    queue.append((key, target))
    if not settings.tool_installation_v2:
        return None
    graph = Manifest(nodes=nodes, edges=edges)
    if any(p.required and p.status == "depth_exceeded" for p in inspect_paths(graph)):
        raise conflict()
    return graph.model_dump(mode="json")
