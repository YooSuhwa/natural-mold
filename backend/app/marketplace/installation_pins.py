"""Resolve private installation targets without opening credentials or executing tools."""

from datetime import UTC, datetime
from typing import Any
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.authz.connection_pins import profile_for
from app.authz.credential_binding_scope import selected_binding
from app.authz.org_context import OrgContext
from app.authz.scoping import private_scoped
from app.marketplace.dependency_plans import Path, Review, conflict, pending
from app.marketplace.intake_boundary import Intake, verify_locked
from app.models.agent import Agent
from app.models.credential import Credential
from app.models.installation_plan import InstallationDependency
from app.models.marketplace import MarketplaceInstallation
from app.models.mcp_server import McpServer
from app.models.mcp_tool import McpTool
from app.models.organization import Tenant
from app.models.resource_credential_binding import ResourceCredentialBinding
from app.models.skill import Skill
from app.models.skill_intake import SkillInspection, SkillInstallation, SkillIntake
from app.models.skill_revision import SkillRevision
from app.models.tool import Tool
from app.schemas.tool_requirements import Requirement
from app.services.execution_contract.identity import digest
from app.services.skill_requirements import requirement_version
from app.skills.intake import evidence, policy


def resource_version(kind: str, target: Any) -> str:
    return digest(
        [
            kind,
            target.name,
            str(target.updated_at),
            getattr(target, "content_hash", None),
            str(getattr(target, "current_revision_id", None)),
        ]
    )


async def locked_skill(db: AsyncSession, ctx: OrgContext, skill: Skill) -> evidence.Evidence:
    if (skill.tenant_id, skill.org_id, skill.user_id) != (ctx.tenant_id, ctx.org_id, ctx.user_id):
        raise conflict()
    await db.execute(select(Tenant.id).filter_by(id=ctx.tenant_id).with_for_update(read=True))
    rules = await policy.current(db, ctx.tenant_id)
    if rules.stopped or rules.mode != "enforce":
        raise pending()
    link = await db.scalar(
        select(SkillInstallation)
        .filter_by(**evidence.scope(ctx), skill_id=skill.id, revision_id=skill.current_revision_id)
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    if not link or link.hold_state != "active":
        raise pending()
    for model, key in ((SkillIntake, link.intake_id), (SkillInspection, link.inspection_id)):
        if not await db.scalar(
            select(model.id).filter_by(**evidence.scope(ctx), id=key).with_for_update()
        ):
            raise conflict()
    await db.execute(
        select(SkillRevision.id).filter_by(skill_id=skill.id, id=link.revision_id).with_for_update()
    )
    proof = await evidence.verify(db, ctx, skill, required=True)
    if not proof or proof.hold_state != "active" or not proof.version_pin:
        raise pending()
    return proof


def bind_skill(row: InstallationDependency, target: UUID, proof: evidence.Evidence) -> None:
    if row.intake_id and row.intake_id != proof.intake_id:
        raise conflict()
    row.target_id = target
    row.intake_id = proof.intake_id
    row.installation_id = proof.installation_id
    row.skill_revision_id = proof.skill_revision_id
    row.version_pin = proof.version_pin
    row.inspection_id = proof.inspection_id
    row.report_digest = proof.report_digest
    row.decision_digest = proof.decision_digest
    verify_locked(
        row,
        Intake(
            row.plan_id,
            proof.intake_id,
            row.required,
            "clear" if proof.hold_state == "active" else proof.hold_state,
            201,
            proof.report_digest,
            proof.decision_digest,
            proof.installation_id,
            proof.skill_revision_id,
            proof.expires_at,
        ),
        datetime.now(UTC),
    )


async def tool_account(
    db: AsyncSession, ctx: OrgContext, path: Path, key: UUID
) -> Credential | None:
    if path.kind == "mcp":
        tool = await db.get(McpTool, key, with_for_update=True, populate_existing=True)
        if not tool or not tool.enabled:
            raise conflict()
        resource = await db.get(
            McpServer, tool.server_id, with_for_update=True, populate_existing=True
        )
    else:
        resource = await db.get(Tool, key, with_for_update=True, populate_existing=True)
    if resource is None:
        raise conflict()
    version = await requirement_version(
        db,
        ctx,
        Requirement.model_validate(
            {
                "logical_key": path.logical_key,
                "kind": path.kind,
                "target_id": key,
                "required": path.required,
                "exposure": "skill",
                "operations": path.operations,
            }
        ),
    )
    if version != path.version:
        raise conflict()
    account = resource.credential_id
    if resource.credential_mode == "none" and not account:
        return None
    if resource.credential_mode == "per_user":
        account = await db.scalar(
            select(ResourceCredentialBinding.credential_id)
            .filter_by(
                **evidence.scope(ctx),
                resource_type="tool" if path.kind == "tool" else "mcp_server",
                resource_id=resource.id,
            )
            .where(
                selected_binding(
                    profile_for("tool" if path.kind == "tool" else "mcp_server", resource.id)
                )
            )
            .with_for_update()
        )
    credential = await db.scalar(
        private_scoped(
            select(Credential).filter_by(id=account, status="active", is_system=False),
            Credential,
            ctx,
        )
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    if not credential or (
        resource.credential_definition_key
        and resource.credential_definition_key != credential.definition_key
    ):
        raise pending()
    return credential


async def pins(
    db: AsyncSession, ctx: OrgContext, paths: list[Path], bindings: dict[str, UUID]
) -> dict[str, dict[str, Any]]:
    selected = {
        p.path: p
        for p in paths
        if p.path != "root" and p.status not in ("excluded", "depth_exceeded")
    }
    if not bindings.keys() <= selected.keys():
        raise conflict()
    result: dict[str, dict[str, Any]] = {}
    for name, key in sorted(bindings.items(), key=lambda pair: (str(pair[1]), pair[0])):
        path = selected[name]
        fields: dict[str, Any] = {"target_id": key}
        if path.kind == "skill":
            skill = await db.scalar(
                private_scoped(select(Skill).filter_by(id=key), Skill, ctx)
                .with_for_update()
                .execution_options(populate_existing=True)
            )
            if not skill or path.version != resource_version("skill", skill):
                raise conflict()
            proof = await locked_skill(db, ctx, skill)
            fields.update(
                intake_id=proof.intake_id,
                inspection_id=proof.inspection_id,
                installation_id=proof.installation_id,
                skill_revision_id=proof.skill_revision_id,
                report_digest=proof.report_digest,
                decision_digest=proof.decision_digest,
                version_pin=proof.version_pin,
            )
        elif path.kind == "agent":
            agent = await db.scalar(
                private_scoped(select(Agent).filter_by(id=key), Agent, ctx)
                .with_for_update()
                .execution_options(populate_existing=True)
            )
            if not agent or agent.archived_at or path.version != resource_version("agent", agent):
                raise conflict()
        else:
            credential = await tool_account(db, ctx, path, key)
            if credential:
                fields.update(
                    connection_id=credential.id, connection_revision=credential.connection_revision
                )
        result[name] = fields
    return result


async def complete_skill(
    db: AsyncSession, ctx: OrgContext, review: Review, result: MarketplaceInstallation, skill: Skill
) -> None:
    from app.models.installation_plan import SkillToolRequirement
    from app.services.skill_requirements import rows

    proof = await locked_skill(db, ctx, skill)
    root = review.root()
    if (
        result.installed_skill_id != skill.id
        or skill.source_marketplace_version_id != review.plan.version_id
    ):
        raise conflict()
    bind_skill(root, skill.id, proof)
    existing = {r.logical_key: r for r in await rows(db, skill.current_revision_id)}
    for dep in review.rows:
        if dep.status == "excluded" or dep.path == "root":
            continue
        if dep.kind not in ("mcp", "tool") or dep.path.count("/") != 1 or not dep.target_id:
            raise conflict()
        expected = {
            "kind": dep.kind,
            "required": dep.required,
            "target_id": dep.target_id,
            "operations": dep.operations,
            "definition_digest": dep.version,
            "exposure": "skill",
        }
        old = existing.pop(dep.logical_key, None)
        if old:
            if any(getattr(old, k) != v for k, v in expected.items()):
                raise conflict()
        else:
            db.add(
                SkillToolRequirement(
                    skill_revision_id=skill.current_revision_id,
                    tenant_id=ctx.tenant_id,
                    org_id=ctx.org_id,
                    logical_key=dep.logical_key,
                    **expected,
                )
            )
    if existing:
        raise conflict()
    await review.finish(db, result)


async def blueprint_graph(
    db: AsyncSession, ctx: OrgContext, blueprint_id: UUID, spec: dict[str, Any]
):
    from app.authz.attach_rules import require_attachable
    from app.config import settings
    from app.marketplace.dependency_plans import graph_for, inspect_paths, review_exclusions
    from app.marketplace.install.bindings import _agent_blueprint_payload_with_requirements
    from app.models.installation_plan import InstallationPlan
    from app.models.marketplace import MarketplaceVersion
    from app.services.agent_blueprint_graph_types import GraphPlan, McpPlan, ToolPlan

    if not settings.tool_installation_v2:
        raise pending()
    installed = await db.scalar(
        private_scoped(
            select(MarketplaceInstallation).filter_by(
                installed_agent_blueprint_id=blueprint_id, resource_type="agent"
            ),
            MarketplaceInstallation,
            ctx,
        )
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    if not installed or installed.install_status not in ("active", "needs_setup"):
        raise pending()
    version = await db.get(MarketplaceVersion, installed.version_id, populate_existing=True)
    if (
        not version
        or version.item_id != installed.item_id
        or _agent_blueprint_payload_with_requirements(version) != spec
    ):
        raise conflict()
    rows = list(
        await db.scalars(
            select(InstallationDependency)
            .join(InstallationPlan, InstallationPlan.plan_id == InstallationDependency.plan_id)
            .where(
                InstallationPlan.tenant_id == ctx.tenant_id,
                InstallationPlan.org_id == ctx.org_id,
                InstallationPlan.actor_id == ctx.user_id,
                InstallationPlan.version_id == version.id,
                InstallationPlan.item_id == version.item_id,
                InstallationPlan.confirmation_digest.is_not(None),
                InstallationPlan.marketplace_installation_id == installed.id,
                InstallationDependency.marketplace_installation_id == installed.id,
            )
            .with_for_update()
            .execution_options(populate_existing=True)
        )
    )
    if not rows or len({r.plan_id for r in rows}) != 1:
        raise pending()
    original = inspect_paths(graph_for(version))
    excluded = {r.path for r in rows if r.status == "excluded"}
    paths = review_exclusions(
        original, [p.path for p in original if p.can_exclude and p.path in excluded]
    )
    indexed = {r.path: r for r in rows}
    if len(rows) != len(paths) or len(indexed) != len(paths):
        raise conflict()
    expected = {p.path for p in paths if p.status != "excluded" and p.path != "root"}
    selected = {r.path: r.target_id for r in rows if r.target_id}
    if selected.keys() != expected:
        raise conflict()
    targets = await pins(db, ctx, paths, selected)
    ids: dict[str, list[UUID]] = {"skill": [], "agent": [], "mcp": [], "tool": []}
    for path in paths:
        row = indexed.get(path.path)
        if (
            not row
            or any(
                getattr(row, key) != value
                for key, value in path.model_dump(mode="json", exclude={"can_exclude"}).items()
            )
            or any(getattr(row, key) != value for key, value in targets.get(path.path, {}).items())
        ):
            raise conflict()
        if row.target_id and row.path.count("/") == 1 and row.target_id not in ids[row.kind]:
            ids[row.kind].append(row.target_id)
    await require_attachable(db, ctx, tool_ids=ids["tool"], mcp_tool_ids=ids["mcp"])
    return GraphPlan(
        ctx,
        ToolPlan(tuple(ids["tool"]), ()),
        tuple(ids["skill"]),
        McpPlan(tuple(ids["mcp"]), (), (), ()),
        tuple(ids["agent"]),
    )


async def choices(
    db: AsyncSession, ctx: OrgContext, paths: list[Path]
) -> dict[str, dict[UUID, str]]:
    from app.authz.tool_definitions import DefinitionPin

    wanted = {
        (p.kind, p.version)
        for p in paths
        if p.path != "root" and p.status not in ("excluded", "depth_exceeded")
    }
    candidates: dict[tuple[str, str], dict[UUID, str]] = {pair: {} for pair in wanted}
    kinds = {kind for kind, _ in wanted}
    if "tool" in kinds:
        for tool in await db.scalars(
            private_scoped(select(Tool).filter_by(enabled=True), Tool, ctx)
        ):
            pin = DefinitionPin.function(ctx.tenant_id, tool, True)
            if (pin.kind, pin.version) in candidates:
                candidates[pin.kind, pin.version][tool.id] = tool.name
    if "mcp" in kinds:
        for remote, server in await db.execute(
            private_scoped(
                select(McpTool, McpServer)
                .join(McpServer, McpTool.server_id == McpServer.id)
                .where(McpTool.enabled.is_(True)),
                McpServer,
                ctx,
            )
        ):
            pin = DefinitionPin.mcp(ctx.tenant_id, remote, server, True)
            if (pin.kind, pin.version) in candidates:
                candidates[pin.kind, pin.version][remote.id] = f"{server.name} · {remote.name}"
    if "skill" in kinds:
        for skill in await db.scalars(private_scoped(select(Skill), Skill, ctx)):
            key = ("skill", resource_version("skill", skill))
            if key in candidates:
                candidates[key][skill.id] = skill.name
    if "agent" in kinds:
        for agent in await db.scalars(
            private_scoped(select(Agent).filter_by(archived_at=None), Agent, ctx)
        ):
            key = ("agent", resource_version("agent", agent))
            if key in candidates:
                candidates[key][agent.id] = agent.name
    return {
        p.path: candidates[p.kind, p.version]
        for p in paths
        if p.path != "root" and p.status not in ("excluded", "depth_exceeded")
    }
