"""Installer-scoped review. An intake receipt never grants execution."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any, Literal
from uuid import UUID, uuid4

from fastapi import HTTPException
from pydantic import BaseModel, ConfigDict, Field, TypeAdapter, ValidationError
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.authz.catalog_scope import load_private_installation
from app.authz.org_context import OrgContext
from app.config import settings
from app.dependencies import CurrentUser
from app.error_codes import marketplace_item_not_found
from app.exceptions import AppError
from app.marketplace.access import ItemAuthorizer
from app.marketplace.install.common import _resolve_version
from app.marketplace.install.source_gate import installable_source
from app.marketplace.install_locks import lock_marketplace_item_install
from app.marketplace.schemas import ReviewedPaths
from app.models.installation_plan import InstallationDependency, InstallationPlan
from app.models.marketplace import MarketplaceVersion
from app.models.organization import Organization
from app.services.dependency_graph import topological
from app.services.execution_contract.identity import digest
from app.services.tenants.versioning import utc_timestamp


class PlanRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    version_id: UUID | None = None
    installation_id: UUID | None = None
    client_request_id: UUID = Field(default_factory=uuid4)


class Node(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    logical_key: str = Field(pattern=r"^[a-z][a-z0-9._-]{0,79}$")
    kind: Literal["agent", "skill", "mcp", "tool"]
    version: str = Field(pattern=r"^[a-f0-9]{64}$")


class Edge(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    parent: str
    child: str
    required: bool = Field(strict=True)
    operations: tuple[Literal["read", "write", "send", "delete", "delegate"], ...] = Field(
        min_length=1, max_length=5
    )


class Manifest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    nodes: list[Node] = Field(max_length=256)
    edges: list[Edge] = Field(max_length=512)


class Path(Node):
    path: str
    required: bool
    operations: tuple[str, ...]
    status: Literal["inspection_required", "binding_required", "depth_exceeded", "consent_required"]


class BindingGroup(BaseModel):
    paths: list[str]
    required: bool
    operations: tuple[str, ...]


def binding_groups(paths: list[Path]) -> list[BindingGroup]:
    """Group identical unresolved nodes only. This grants no account or consent."""
    groups: dict[tuple[str, str, str, tuple[str, ...]], BindingGroup] = {}
    for path in paths:
        if path.status != "binding_required":
            continue
        ops = tuple(sorted(path.operations))
        key = path.kind, path.logical_key, path.version, ops
        group = groups.setdefault(key, BindingGroup(paths=[], required=False, operations=ops))
        group.paths.append(path.path)
        group.required |= path.required
    return list(groups.values())


class PlanView(BaseModel):
    plan_id: UUID
    client_request_id: UUID
    digest: str
    expires_at: datetime
    dependencies: list[Path]
    bindings_required: list[BindingGroup]


def conflict() -> AppError:
    return AppError(
        code="installation_plan_changed",
        message="설치할 버전과 권한을 다시 확인해 주세요.",
        status=409,
    )


def inspect_paths(graph: Manifest) -> list[Path]:
    nodes = {n.logical_key: n for n in graph.nodes}
    if "root" not in nodes or len(nodes) != len(graph.nodes):
        raise conflict()
    edges: dict[str, list[Edge]] = {}
    pairs = set()
    for edge in graph.edges:
        pair = edge.parent, edge.child
        if (
            len(set(edge.operations)) != len(edge.operations)
            or pair in pairs
            or edge.parent not in nodes
            or edge.child not in nodes
            or edge.child == "root"
        ):
            raise conflict()
        pairs.add(pair)
        edges.setdefault(edge.parent, []).append(edge)
    topological(pairs)
    stack: list[tuple[str, str, bool, tuple[str, ...], int]] = [
        ("root", "root", True, ("read",), 0)
    ]
    paths = []
    visited = set()
    while stack:
        key, path, required, operations, depth = stack.pop()
        if len(paths) >= 512 or len(path) > 1000:
            raise conflict()
        visited.add(key)
        node = nodes[key]
        status = (
            "inspection_required"
            if node.kind == "skill"
            else ("consent_required" if node.kind == "agent" else "binding_required")
        )
        if depth > 1:
            status = "depth_exceeded"
        paths.append(
            Path(
                **node.model_dump(),
                path=path,
                required=required,
                operations=operations,
                status=status,
            )
        )
        for edge in reversed(edges.get(key, [])):
            stack.append(
                (
                    edge.child,
                    path + "/" + edge.child,
                    required and edge.required,
                    edge.operations,
                    depth + int(nodes[edge.child].kind == "agent"),
                )
            )
    if visited != set(nodes):
        raise conflict()
    return paths


def graph_for(version: MarketplaceVersion) -> Manifest:
    payload = version.payload
    if not isinstance(payload, dict):
        raise conflict()
    try:
        if "dependency_graph" in payload:
            graph = Manifest.model_validate(payload["dependency_graph"])
            root = next((node for node in graph.nodes if node.logical_key == "root"), None)
            if not root or root.kind != version.resource_type:
                raise conflict()
            return graph
        if version.resource_type not in ("agent", "skill", "mcp"):
            raise conflict()
        nodes = [
            Node(
                logical_key="root",
                kind=version.resource_type,
                version=digest([version.version_label, version.content_hash]),
            )
        ]
        edges = []
        for i, row in enumerate(version.dependency_requirements or []):
            kind = row.get("type")
            if kind == "mcp_tool":
                kind = "mcp"
            node = Node(logical_key=f"dependency.{i}", kind=kind, version=digest(row))
            nodes.append(node)
            edges.append(
                Edge(
                    parent="root",
                    child=node.logical_key,
                    required=row.get("required", True),
                    operations=("read",),
                )
            )
        return Manifest(nodes=nodes, edges=edges)
    except (ValidationError, TypeError, AttributeError):
        raise conflict() from None


async def _fingerprint(
    db: AsyncSession, ctx: OrgContext, version: MarketplaceVersion, previous: UUID | None
) -> tuple[str, list[Path]]:
    existing = None
    if previous:
        installed = await load_private_installation(db, previous, ctx)
        if (
            not installed
            or installed.item_id != version.item_id
            or installed.user_id != ctx.user_id
        ):
            raise marketplace_item_not_found()
        existing = [str(previous), str(installed.version_id), installed.updated_at.isoformat()]
    paths = inspect_paths(graph_for(version))
    org = await db.get_one(Organization, ctx.org_id, populate_existing=True)
    if org.tenant_id != ctx.tenant_id or org.status != "active":
        raise conflict()
    return digest(
        [
            2,
            str(ctx.tenant_id),
            str(ctx.org_id),
            str(ctx.user_id),
            org.authz_epoch,
            str(version.item_id),
            str(version.id),
            version.content_hash,
            digest(version.payload),
            existing,
            [p.model_dump(mode="json") for p in paths],
        ]
    ), paths


async def create_plan(
    db: AsyncSession,
    ctx: OrgContext,
    user: CurrentUser,
    item_id: UUID,
    body: PlanRequest,
    authorize: ItemAuthorizer | None,
) -> PlanView:
    item = await installable_source(db, item_id, ctx, user, authorize)
    await lock_marketplace_item_install(db, item_id=item.id)
    await db.refresh(item, ["latest_version_id"])
    version = await _resolve_version(db, item=item, version_id=body.version_id)
    value, paths = await _fingerprint(db, ctx, version, body.installation_id)
    identity = {
        "tenant_id": ctx.tenant_id,
        "org_id": ctx.org_id,
        "actor_id": ctx.user_id,
        "client_request_id": body.client_request_id,
    }
    plan = await db.scalar(select(InstallationPlan).filter_by(**identity).with_for_update())
    now = datetime.now(UTC)
    if plan:
        if plan.plan_digest != value or utc_timestamp(plan.expires_at) <= now:
            raise conflict()
    else:
        plan = InstallationPlan(
            **identity,
            item_id=item.id,
            version_id=version.id,
            previous_id=body.installation_id,
            plan_digest=value,
            expires_at=now + timedelta(minutes=15),
        )
        db.add(plan)
        await db.flush()
        for path in paths:
            db.add(
                InstallationDependency(
                    tenant_id=ctx.tenant_id,
                    org_id=ctx.org_id,
                    plan_id=plan.plan_id,
                    **path.model_dump(mode="json"),
                )
            )
    result = PlanView(
        plan_id=plan.plan_id,
        client_request_id=plan.client_request_id,
        digest=value,
        expires_at=utc_timestamp(plan.expires_at),
        dependencies=paths,
        bindings_required=binding_groups(paths),
    )
    await db.commit()
    return result


def needs_evidence(payload: dict[str, Any]) -> bool:
    if not isinstance(payload, dict):
        return True
    version = payload.get("manifest_version", 1)
    return "dependency_graph" in payload or type(version) is not int or version != 1


def pending(plan_id: UUID | None = None) -> AppError:
    return AppError(
        code="intake_required",
        message="스킬 검사와 연결 확인을 마친 뒤 설치할 수 있습니다.",
        status=409,
        details={"plan_id": str(plan_id)} if plan_id else {},
    )


async def require_evidence(
    db: AsyncSession,
    ctx: OrgContext,
    version: MarketplaceVersion,
    body: ReviewedPaths,
    previous: UUID | None = None,
) -> None:
    if not (
        body.plan_id
        or body.digest
        or body.bindings
        or body.consents
        or body.excluded_paths
        or body.client_request_id
        or needs_evidence(version.payload)
        or (settings.tool_installation_v2 and version.resource_type in ("agent", "skill"))
    ):
        return
    if not body.plan_id:
        raise pending()
    plan = await db.scalar(
        select(InstallationPlan)
        .filter_by(
            plan_id=body.plan_id, tenant_id=ctx.tenant_id, org_id=ctx.org_id, actor_id=ctx.user_id
        )
        .with_for_update()
    )
    if (
        not plan
        or plan.previous_id != previous
        or utc_timestamp(plan.expires_at) <= datetime.now(UTC)
        or plan.client_request_id != body.client_request_id
    ):
        raise conflict()
    value, paths = await _fingerprint(db, ctx, version, previous)
    if plan.plan_digest != value or value != body.digest:
        raise conflict()
    known = {p.path for p in paths}
    omitted = set(body.excluded_paths)
    bound = set(body.bindings)
    consented = set(body.consents)
    omitted.update(p for p in known if any(p.startswith(k + "/") for k in body.excluded_paths))
    if (
        not (omitted | bound | consented) <= known
        or omitted.intersection(consented | bound)
        or len(consented) != len(body.consents)
        or len(set(body.excluded_paths)) != len(body.excluded_paths)
    ):
        raise conflict()
    if any(p.required and (p.path in omitted or p.status == "depth_exceeded") for p in paths):
        raise HTTPException(409, "필수 연결을 제외하거나 허용된 위임 깊이를 넘을 수 없습니다.")
    from app.marketplace.intake_boundary import verify_locked

    locked = (
        await db.scalars(
            select(InstallationDependency)
            .filter_by(plan_id=plan.plan_id, org_id=ctx.org_id, tenant_id=ctx.tenant_id)
            .with_for_update()
        )
    ).all()
    if {
        (r.path, r.logical_key, r.required, r.version, r.kind, tuple(r.operations), r.status)
        for r in locked
    } != {
        (p.path, p.logical_key, p.required, p.version, p.kind, p.operations, p.status)
        for p in paths
    }:
        raise conflict()
    for row in locked:
        if row.kind == "skill" and row.path not in omitted:
            verify_locked(row, None, datetime.now(UTC))
    # The intake service must re-lock and verify both digests in the commit transaction.
    # Never derive inspection evidence or a successful installation from the client's DTO.
    raise pending(plan.plan_id)


async def portable_graph(
    db: AsyncSession, kind: Literal["skill", "agent"], source: Any, content_hash: str
) -> dict | None:
    from app.services.dependency_graph import check_children
    from app.services.skill_requirements import rows

    nodes = [Node(logical_key="root", kind=kind, version=digest(content_hash))]
    edges = []

    async def add_skill(skill: Any, parent: str) -> None:
        for row in await rows(db, skill.current_revision_id):
            logical = row.logical_key if parent == "root" else parent + "." + row.logical_key
            if logical == "root" or len(logical) > 80:
                raise conflict()
            if row.kind not in ("tool", "mcp"):
                raise conflict()
            nodes.append(
                Node(
                    logical_key=logical,
                    kind=row.kind,
                    version=digest([row.definition_digest, row.operations, row.exposure]),
                )
            )
            edges.append(
                Edge(
                    parent=parent,
                    child=logical,
                    required=row.required,
                    operations=TypeAdapter(
                        tuple[Literal["read", "write", "send", "delete"], ...]
                    ).validate_python(row.operations),
                )
            )

    if kind == "agent" and not settings.tool_installation_v2:
        revisions = [link.skill.current_revision_id for link in source.skill_links if link.skill]
        from app.models.installation_plan import SkillToolRequirement

        if not revisions or not await db.scalar(
            select(SkillToolRequirement.logical_key)
            .where(SkillToolRequirement.skill_revision_id.in_(revisions))
            .limit(1)
        ):
            return None
    if kind == "skill":
        await add_skill(source, "root")
    else:
        await check_children(
            db,
            OrgContext(user_id=source.user_id, tenant_id=source.tenant_id, org_id=source.org_id),
            source.id,
            [link.sub_agent_id for link in source.sub_agent_links],
        )
        for category, links in (
            ("skill", source.skill_links),
            ("mcp", source.mcp_tool_links),
            ("tool", source.tool_links),
            ("agent", source.sub_agent_links),
        ):
            for i, link in enumerate(links):
                logical = f"{category}.{i}"
                if link.link_status != "active":
                    raise conflict()
                target = getattr(
                    link, {"mcp": "mcp_tool", "agent": "sub_agent"}.get(category, category)
                )
                if target is None:
                    raise conflict()
                revision = [
                    category,
                    getattr(target, "name", None),
                    getattr(target, "content_hash", None),
                    str(getattr(target, "updated_at", None)),
                    getattr(target, "input_schema", None),
                ]
                if category not in ("agent", "skill", "mcp", "tool"):
                    raise conflict()
                nodes.append(Node(logical_key=logical, kind=category, version=digest(revision)))
                edges.append(
                    Edge(
                        parent="root",
                        child=logical,
                        required=link.required,
                        operations=("delegate",) if category == "agent" else ("read",),
                    )
                )
                if category == "skill":
                    await add_skill(target, logical)
    if not settings.tool_installation_v2 and (
        not edges or (kind == "agent" and all(e.parent == "root" for e in edges))
    ):
        return None
    graph = Manifest(nodes=nodes, edges=edges)
    inspect_paths(graph)
    return graph.model_dump(mode="json")
