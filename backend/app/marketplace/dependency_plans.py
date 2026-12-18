"""Installer-scoped review. An intake receipt never grants execution."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any, Literal
from uuid import UUID, uuid4

from fastapi import HTTPException
from pydantic import BaseModel, ConfigDict, Field, ValidationError
from sqlalchemy import select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.authz.catalog_scope import load_private_installation
from app.authz.org_context import OrgContext
from app.config import settings
from app.dependencies import CurrentUser
from app.error_codes import marketplace_item_not_found
from app.exceptions import AppError
from app.marketplace.access import ItemAuthorizer
from app.marketplace.install.common import _resolve_version
from app.marketplace.install.source_gate import installable_source, recheck_locked_source
from app.marketplace.install_locks import lock_marketplace_item_install
from app.marketplace.schemas import ReviewedPaths
from app.models.installation_plan import InstallationDependency, InstallationPlan
from app.models.marketplace import MarketplaceInstallation, MarketplaceItem, MarketplaceVersion
from app.models.organization import Organization
from app.services.dependency_graph import topological
from app.services.execution_contract.identity import digest
from app.services.tenants.versioning import utc_timestamp


class PlanRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    bindings: dict[str, UUID] = Field(default_factory=dict, max_length=512)
    version_id: UUID | None = None
    installation_id: UUID | None = None
    client_request_id: UUID = Field(default_factory=uuid4)
    excluded_paths: list[str] = Field(default_factory=list, max_length=512)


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
    can_exclude: bool = False
    required: bool
    operations: tuple[str, ...]
    status: Literal[
        "inspection_required", "binding_required", "depth_exceeded", "consent_required", "excluded"
    ]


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
    enabled: bool
    choices: dict[str, dict[UUID, str]]
    accounts: dict[str, str]
    bindings: dict[str, UUID]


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
    if any(nodes[key].kind in ("tool", "mcp") for key in edges):
        raise conflict()
    optional_edges = {(e.parent, e.child) for e in graph.edges if not e.required}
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
                can_exclude=tuple(path.split("/")[-2:]) in optional_edges,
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


def review_exclusions(paths: list[Path], excluded: list[str]) -> list[Path]:
    """Excluding one optional branch never removes the same dependency on other paths."""
    if not excluded:
        return paths
    roots = set(excluded)
    if len(roots) != len(excluded) or not roots <= {
        p.path for p in paths if p.can_exclude and not p.required
    }:
        raise conflict()
    return [
        p.model_copy(update={"status": "excluded"})
        if p.path in roots or any(p.path.startswith(root + "/") for root in roots)
        else p
        for p in paths
    ]


async def _fingerprint(
    db: AsyncSession,
    ctx: OrgContext,
    version: MarketplaceVersion,
    previous: UUID | None,
    excluded: list[str],
    bindings: dict[str, UUID],
) -> tuple[str, list[Path], dict[str, dict[str, Any]]]:
    from app.marketplace.installation_pins import pins

    await db.refresh(version, with_for_update=True)
    existing = None
    if previous:
        await db.execute(
            select(MarketplaceInstallation.id)
            .filter_by(id=previous, user_id=ctx.user_id, org_id=ctx.org_id, tenant_id=ctx.tenant_id)
            .with_for_update()
        )
        installed = await load_private_installation(db, previous, ctx)
        if (
            not installed
            or installed.item_id != version.item_id
            or installed.user_id != ctx.user_id
        ):
            raise marketplace_item_not_found()
        existing = [str(previous), str(installed.version_id), installed.updated_at.isoformat()]
    paths = review_exclusions(inspect_paths(graph_for(version)), excluded)
    targets = await pins(db, ctx, paths, bindings)
    latest = await db.scalar(
        select(MarketplaceItem.latest_version_id).filter_by(id=version.item_id)
    )
    org = await db.get_one(Organization, ctx.org_id, populate_existing=True, with_for_update=True)
    if org.tenant_id != ctx.tenant_id or org.status != "active":
        raise conflict()
    return (
        digest(
            [
                2,
                str(ctx.tenant_id),
                str(ctx.org_id),
                str(ctx.user_id),
                org.authz_epoch,
                str(version.item_id),
                str(version.id),
                str(latest),
                {key: {k: str(v) for k, v in fields.items()} for key, fields in targets.items()},
                version.content_hash,
                version.credential_requirements,
                version.execution_profile,
                digest(version.payload),
                existing,
                [p.model_dump(mode="json", exclude={"can_exclude"}) for p in paths],
            ]
        ),
        paths,
        targets,
    )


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
    item = await recheck_locked_source(db, item, ctx, user, authorize)
    version = await _resolve_version(db, item=item, version_id=body.version_id)
    value, paths, targets = await _fingerprint(
        db, ctx, version, body.installation_id, body.excluded_paths, body.bindings
    )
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
        try:
            async with db.begin_nested():
                db.add(plan)
                await db.flush()
        except IntegrityError:
            if await db.scalar(select(InstallationPlan.plan_id).filter_by(**identity)):
                raise conflict() from None
            raise
        for path in paths:
            db.add(
                InstallationDependency(
                    tenant_id=ctx.tenant_id,
                    org_id=ctx.org_id,
                    plan_id=plan.plan_id,
                    **targets.get(path.path, {}),
                    **path.model_dump(mode="json", exclude={"can_exclude"}),
                )
            )
    from app.marketplace.installation_pins import choices
    from app.models.credential import Credential

    names = dict(
        (
            await db.execute(
                select(Credential.id, Credential.name).where(
                    Credential.id.in_(
                        [v["connection_id"] for v in targets.values() if "connection_id" in v]
                    ),
                    Credential.user_id == ctx.user_id,
                    Credential.org_id == ctx.org_id,
                    Credential.tenant_id == ctx.tenant_id,
                )
            )
        )
        .tuples()
        .all()
    )
    result = PlanView(
        choices=await choices(db, ctx, paths) if settings.tool_installation_v2 else {},
        accounts={
            path: names[v["connection_id"]] for path, v in targets.items() if "connection_id" in v
        },
        plan_id=plan.plan_id,
        client_request_id=plan.client_request_id,
        digest=value,
        expires_at=utc_timestamp(plan.expires_at),
        enabled=settings.tool_installation_v2,
        bindings=body.bindings,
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


@dataclass
class Review:
    plan: InstallationPlan
    rows: list[InstallationDependency]
    confirmation: str
    replay: MarketplaceInstallation | None = None

    def root(self) -> InstallationDependency:
        return next(r for r in self.rows if r.path == "root")

    async def finish(
        self, db: AsyncSession, result: MarketplaceInstallation
    ) -> MarketplaceInstallation:
        plan = self.plan
        if (result.tenant_id, result.org_id, result.user_id, result.item_id, result.version_id) != (
            plan.tenant_id,
            plan.org_id,
            plan.actor_id,
            plan.item_id,
            plan.version_id,
        ) or utc_timestamp(plan.expires_at) <= datetime.now(UTC):
            raise conflict()
        if self.replay:
            return self.replay
        if any(
            r.kind == "skill" and r.status != "excluded" and not r.installation_id
            for r in self.rows
        ):
            raise pending(plan.plan_id)
        await db.execute(
            update(InstallationDependency)
            .where(
                InstallationDependency.marketplace_installation_id == result.id,
                InstallationDependency.tenant_id == plan.tenant_id,
                InstallationDependency.org_id == plan.org_id,
            )
            .values(marketplace_installation_id=None)
        )
        for row in self.rows:
            row.marketplace_installation_id = result.id
        plan.marketplace_installation_id = result.id
        plan.confirmation_digest = self.confirmation
        await db.flush()
        return result


async def require_evidence(
    db: AsyncSession,
    ctx: OrgContext,
    version: MarketplaceVersion,
    body: ReviewedPaths,
    previous: UUID | None = None,
    *,
    intake: bool = False,
) -> Review | None:
    reviewed = bool(
        body.plan_id
        or body.digest
        or body.bindings
        or body.consents
        or body.excluded_paths
        or body.client_request_id
    )
    if not reviewed and not needs_evidence(version.payload):
        return None
    if not settings.tool_installation_v2 or not body.plan_id:
        raise pending()
    if type(version.payload.get("manifest_version", 1)) is not int or version.payload.get(
        "manifest_version", 1
    ) not in (1, 2):
        raise conflict()
    plan = await db.scalar(
        select(InstallationPlan)
        .filter_by(
            plan_id=body.plan_id, tenant_id=ctx.tenant_id, org_id=ctx.org_id, actor_id=ctx.user_id
        )
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    if (
        not plan
        or plan.previous_id != previous
        or (plan.item_id, plan.version_id) != (version.item_id, version.id)
        or utc_timestamp(plan.expires_at) <= datetime.now(UTC)
        or plan.client_request_id != body.client_request_id
        or plan.plan_digest != body.digest
    ):
        raise conflict()
    confirmation = digest(body.model_dump(mode="json"))
    if plan.marketplace_installation_id:
        installed = await load_private_installation(db, plan.marketplace_installation_id, ctx)
        if (
            intake
            or not installed
            or installed.user_id != ctx.user_id
            or installed.version_id != version.id
            or installed.item_id != version.item_id
            or installed.install_status not in ("active", "needs_setup")
            or plan.confirmation_digest != confirmation
        ):
            raise conflict()
        return Review(plan, [], confirmation, installed)
    value, paths, targets = await _fingerprint(
        db, ctx, version, previous, body.excluded_paths, body.bindings
    )
    if value != plan.plan_digest:
        raise conflict()
    if any(p.status == "depth_exceeded" for p in paths):
        raise HTTPException(
            409, "허용된 위임 깊이를 넘는 선택 항목을 제외하거나 연결을 수정해 주세요."
        )
    active = {p.path for p in paths if p.status != "excluded"}
    if not set(body.consents) <= active or len(set(body.consents)) != len(body.consents):
        raise conflict()
    if set(body.consents) != active or set(body.bindings) != active - {"root"}:
        raise pending(plan.plan_id)
    if (
        version.resource_type == "skill"
        and not intake
        and (previous is not None or not getattr(body, "credential_bindings", None))
    ):
        raise pending(plan.plan_id)
    locked = list(
        await db.scalars(
            select(InstallationDependency)
            .filter_by(plan_id=plan.plan_id, org_id=ctx.org_id, tenant_id=ctx.tenant_id)
            .order_by(InstallationDependency.path)
            .with_for_update()
            .execution_options(populate_existing=True)
        )
    )
    if {
        (r.path, r.logical_key, r.required, r.version, r.kind, tuple(r.operations), r.status)
        for r in locked
    } != {
        (p.path, p.logical_key, p.required, p.version, p.kind, p.operations, p.status)
        for p in paths
    }:
        raise conflict()
    for row in locked:
        expected = targets.get(row.path, {})
        if (
            row.manifest_version != 2
            or row.marketplace_installation_id
            or any(getattr(row, k) != v for k, v in expected.items())
        ):
            raise conflict()
        if row.kind == "skill" and row.path != "root" and row.path in active:
            row.reused = True
    return Review(plan, locked, confirmation)
