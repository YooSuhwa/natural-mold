"""Revalidate owner, published source, byte identity and catalog decisions for managed documents."""

import asyncio
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.agent_runtime.personal_sandbox_document import BUNDLED_DOCUMENT_HASHES as HASHES
from app.authz.catalog_fanout import enabled_entries
from app.authz.company_catalog import company_tier, stored_policy
from app.authz.org_catalog_queries import CatalogEntry
from app.authz.org_context import OrgContext
from app.authz.scoping import private_scope_predicate
from app.config import settings
from app.exceptions import AppError
from app.feature_settings import MOLDY_MAIN, effective_setting
from app.models.agent import Agent
from app.models.marketplace import MarketplaceInstallation, MarketplaceItem, MarketplaceVersion
from app.models.moldy import MoldyProfile
from app.models.organization import Organization, Tenant
from app.models.skill import AgentSkillLink, Skill
from app.skills.package_hash import PackageHashError, compute_package_tree_hash
from app.storage.paths import run_data_path_or_none


async def matches_tree(path: str | None, ctx: OrgContext, slug: str) -> bool:
    root = run_data_path_or_none(path, ctx.tenant_id) if path else None
    if root is None or slug not in HASHES:
        return False
    try:
        return await asyncio.to_thread(compute_package_tree_hash, root) == HASHES[slug]
    except (PackageHashError, OSError):
        return False


def sources():
    return (
        select(MarketplaceItem, MarketplaceVersion)
        .join(MarketplaceVersion, MarketplaceVersion.item_id == MarketplaceItem.id)
        .where(
            MarketplaceItem.is_system.is_(True),
            MarketplaceItem.resource_type == "skill",
            MarketplaceItem.status == "published",
            MarketplaceItem.moderation_status == "approved",
            MarketplaceItem.source_kind == "system_seed",
            MarketplaceItem.visibility == "system",
            MarketplaceItem.source_external_id == MarketplaceItem.slug,
            MarketplaceItem.slug.in_(tuple(HASHES)),
            MarketplaceVersion.resource_type == "skill",
            MarketplaceVersion.payload_kind == "skill_package",
        )
    )


async def allowed(db: AsyncSession, ctx: OrgContext, key: UUID, slug: str) -> bool:
    org = await db.get(Organization, ctx.org_id)
    tenant = await db.get(Tenant, ctx.tenant_id)
    if org is None or tenant is None or org.tenant_id != tenant.id:
        return False
    return bool(
        enabled_entries(
            [CatalogEntry("skill", key, slug, "platform")],
            company_tier(tenant),
            stored_policy(org.settings),
            ctx.org_id,
        )
    )


async def _require_assignment_agent(db: AsyncSession, ctx: OrgContext, agent_id: UUID) -> None:
    from app.authz.private_actor import require_private_actor
    from app.error_codes import marketplace_item_not_found

    await require_private_actor(db, ctx)
    if (await effective_setting(db, MOLDY_MAIN, ctx)).value is not True:
        raise marketplace_item_not_found()
    assignment = await db.scalar(
        select(Agent)
        .join(MoldyProfile, MoldyProfile.agent_id == Agent.id)
        .where(
            private_scope_predicate(Agent, ctx),
            private_scope_predicate(MoldyProfile, ctx),
            Agent.id == agent_id,
            Agent.is_moldy_managed.is_(True),
            Agent.archived_at.is_(None),
            Agent.status == "active",
            Agent.identity_mode == "fixed",
            Agent.runtime_profile == "standard",
            MoldyProfile.provision_state == "ready",
        )
        .execution_options(populate_existing=True)
    )
    if not assignment or assignment.runtime_policy != {"version": 1}:
        raise marketplace_item_not_found()


async def authorize_assignment(
    db: AsyncSession, ctx: OrgContext, agent_id: UUID, item_id: UUID, version_id: UUID
) -> dict[str, str]:
    from app.error_codes import marketplace_item_not_found
    from app.skills.intake.catalog import require_original

    await _require_assignment_agent(db, ctx, agent_id)
    row = (
        await db.execute(
            sources()
            .where(
                MarketplaceItem.id == item_id,
                MarketplaceItem.latest_version_id == version_id,
                MarketplaceVersion.id == version_id,
            )
            .execution_options(populate_existing=True)
        )
    ).one_or_none()
    if row is None:
        raise marketplace_item_not_found()
    item, version = row
    if version.credential_requirements or not await allowed(db, ctx, item.id, item.slug):
        raise marketplace_item_not_found()
    tree = HASHES[item.slug]
    await require_original(db, version.id, tree)
    return {
        "agent_id": str(agent_id),
        "org_id": str(ctx.org_id),
        "item_id": str(item.id),
        "version_id": str(version.id),
        "source": "system_seed",
        "sha256": tree,
    }


def pin(skill: Skill, version: MarketplaceVersion) -> dict:
    return {
        "moldy_default": {
            "item_id": str(version.item_id),
            "version_id": str(version.id),
            "sha256": skill.content_hash,
            "slug": skill.slug,
            "source": "system_seed",
            "execution_profile": version.execution_profile,
        }
    }


async def _verified_installation(db: AsyncSession, ctx: OrgContext, skill_id: UUID, *, lock=False):
    from app.skills.intake.catalog import require_original
    from app.skills.intake.evidence import verify

    query = (
        sources()
        .add_columns(Skill, MarketplaceInstallation)
        .join(Skill, Skill.source_marketplace_version_id == MarketplaceVersion.id)
        .join(MarketplaceInstallation, MarketplaceInstallation.installed_skill_id == Skill.id)
        .where(
            private_scope_predicate(Skill, ctx),
            private_scope_predicate(MarketplaceInstallation, ctx),
            MarketplaceInstallation.install_status == "active",
            MarketplaceInstallation.resource_type == "skill",
            MarketplaceInstallation.is_dirty.is_(False),
            MarketplaceInstallation.version_id == MarketplaceVersion.id,
            MarketplaceInstallation.item_id == MarketplaceItem.id,
            Skill.id == skill_id,
            Skill.is_system.is_(True),
            Skill.is_dirty.is_(False),
            Skill.kind == "package",
            Skill.source_marketplace_item_id == MarketplaceItem.id,
            Skill.source_kind == "system_seed",
            Skill.slug == MarketplaceItem.slug,
            Skill.name == MarketplaceItem.slug,
        )
        .execution_options(populate_existing=True)
    )
    if lock:
        query = query.with_for_update(of=(MarketplaceInstallation, Skill))
    rows = (await db.execute(query.limit(2))).all()
    if len(rows) != 1:
        return None
    item, version, skill, installation = rows[0]
    if (
        skill.content_hash != HASHES[item.slug]
        or version.credential_requirements
        or skill.credential_requirements
        or skill.execution_profile != version.execution_profile
        or not await allowed(db, ctx, item.id, item.slug)
        or not await allowed(db, ctx, skill.id, item.slug)
        or not await matches_tree(skill.storage_path, ctx, item.slug)
    ):
        return None
    try:
        await require_original(db, version.id, skill.content_hash)
        proof = await verify(db, ctx, skill, required=True)
    except AppError:
        return None
    if not proof:
        return None
    return item, version, skill, installation, proof


async def verified(db: AsyncSession, ctx: OrgContext, skill_id: UUID):
    row = await _verified_installation(db, ctx, skill_id)
    if not row:
        return None
    _, version, skill, _, _ = row
    return pin(skill, version)


async def approved_links(db: AsyncSession, ctx: OrgContext, links):
    valid = []
    for link in links:
        if link.link_status != "active" or link.delegated_by != ctx.user_id or not link.config:
            continue
        if link.config == await verified(db, ctx, link.skill_id):
            valid.append(link)
    return tuple(valid)


async def documents_allowed(
    db: AsyncSession, ctx: OrgContext, agent_id: UUID, descriptors: list[dict]
) -> bool:
    if not settings.skill_sandbox_enabled or not descriptors:
        return False
    if sum(1 for entry in descriptors if str(entry.get("slug")) in HASHES) > len(HASHES):
        return False
    if (await effective_setting(db, MOLDY_MAIN, ctx)).value is not True:
        return False
    row = (
        await db.execute(
            select(Agent, MoldyProfile)
            .join(MoldyProfile, MoldyProfile.agent_id == Agent.id)
            .where(
                private_scope_predicate(Agent, ctx),
                private_scope_predicate(MoldyProfile, ctx),
                Agent.id == agent_id,
                Agent.is_moldy_managed.is_(True),
                Agent.identity_mode == "fixed",
                Agent.status == "active",
                Agent.archived_at.is_(None),
                Agent.runtime_profile == "standard",
                MoldyProfile.provision_state == "ready",
            )
            .execution_options(populate_existing=True)
        )
    ).one_or_none()
    if not row:
        return False
    agent, profile = row
    if agent.runtime_policy != {"version": 1}:
        return False
    assigned = set((profile.bundle_version or "").split(","))
    seen = set()
    for raw in descriptors:
        slug = raw.get("slug")
        if isinstance(slug, str) and slug not in HASHES:
            from app.authz.moldy_links import attached
            from app.skills.runtime_dict import to_runtime_dict

            try:
                selected_id = UUID(str(raw.get("id")))
            except ValueError:
                return False
            selected = await db.scalar(
                select(AgentSkillLink)
                .where(AgentSkillLink.agent_id == agent_id, AgentSkillLink.skill_id == selected_id)
                .execution_options(populate_existing=True)
            )
            if (
                slug in seen
                or not selected
                or selected.config
                or not selected.skill
                or not raw.get("_inspection")
                or raw.get("_execution_adapter") not in (None, "isolated_script")
                or not await attached(db, ctx, selected, "skill")
                or any(
                    raw.get(key) != value for key, value in to_runtime_dict(selected.skill).items()
                )
                or (raw.get("execution_profile") or {}) != (selected.skill.execution_profile or {})
            ):
                return False
            seen.add(slug)
            continue
        if (
            not isinstance(slug, str)
            or slug not in HASHES
            or slug in seen
            or slug not in assigned
            or raw.get("installed_sha256") != HASHES[slug]
            or raw.get("_execution_adapter") not in (None, "isolated_script")
            or not raw.get("_inspection")
            or raw.get("is_dirty") is not False
        ):
            return False
        seen.add(slug)
        try:
            key = UUID(str(raw.get("id")))
        except ValueError:
            return False
        link = await db.scalar(
            select(AgentSkillLink)
            .where(AgentSkillLink.agent_id == agent_id, AgentSkillLink.skill_id == key)
            .execution_options(populate_existing=True)
        )
        if not link or not link.config or not await approved_links(db, ctx, [link]):
            return False
        expected = link.config["moldy_default"]
        if (
            expected["slug"] != slug
            or expected["version_id"] != raw.get("source_version_id")
            or expected["item_id"] != raw.get("source_item_id")
        ):
            return False
    return True


async def replacement_pin(
    db: AsyncSession,
    ctx: OrgContext,
    profile: MoldyProfile,
    link: AgentSkillLink,
    actor,
    authz,
    *,
    lock=False,
):
    """An explicitly installed revision may replace only the same managed default."""
    from app.authz import registration
    from app.authz.marketplace_access import item_gate
    from app.authz.skill_access import authorize_skill
    from app.models.skill_intake import SkillIntake
    from app.skills.intake import evidence, policy

    config = link.config
    if (
        not isinstance(config, dict)
        or set(config) != {"moldy_default"}
        or not isinstance(config["moldy_default"], dict)
        or link.required
        or link.broken_reason
        or link.link_status != "active"
        or link.delegated_by != ctx.user_id
        or link.agent_id != profile.agent_id
    ):
        return None
    prior = config["moldy_default"]
    try:
        old_id = UUID(str(prior.get("version_id")))
        key = UUID(str(prior.get("item_id")))
    except ValueError:
        return None
    if (
        not link.skill
        or link.skill.source_marketplace_version_id == old_id
        or prior.get("source") != "system_seed"
        or not isinstance(prior.get("sha256"), str)
        or prior.get("slug") not in (profile.bundle_version or "").split(",")
        or not settings.skill_sandbox_enabled
    ):
        return None
    await _require_assignment_agent(db, ctx, profile.agent_id)
    row = await _verified_installation(db, ctx, link.skill_id, lock=lock)
    if not row:
        return None
    item, version, skill, installation, proof = row
    if (
        key != item.id
        or prior.get("slug") != item.slug
        or version.id == old_id
        or proof.hold_state != "active"
        or skill.origin_marketplace_item_id != key
        or skill.origin_marketplace_version_id != version.id
    ):
        return None
    rules = await policy.current(db, ctx.tenant_id)
    if rules.mode != "enforce" or not rules.accepts("marketplace") or rules.execution_stopped:
        return None
    if (await registration.admit(db, ctx, "skill")).needs_review:
        return None
    gate = item_gate(db, authz, ctx, actor, "can_install")
    if gate:
        await gate(key, item)
    await authorize_skill(db, authz, ctx, skill.id, "can_use")
    if not await matches_tree(version.storage_path, ctx, item.slug):
        return None
    receipts = (
        select(SkillIntake.id)
        .filter_by(**evidence.scope(ctx), source="marketplace", state="committed")
        .where(
            SkillIntake.result["marketplace_installation_id"].as_string() == str(installation.id),
            SkillIntake.result["skill_id"].as_string() == str(skill.id),
            SkillIntake.source_ref["market"]["item_id"].as_string() == str(item.id),
        )
    )
    if not await db.scalar(
        receipts.where(
            SkillIntake.id == proof.intake_id,
            SkillIntake.source_ref["market"]["version_id"].as_string() == str(version.id),
        )
    ):
        return None
    if not await db.scalar(
        receipts.where(
            SkillIntake.source_ref["market"]["version_id"].as_string() == str(old_id),
            SkillIntake.content_hash == prior.get("sha256"),
        ).limit(1)
    ):
        return None
    return pin(skill, version)
