"""Register verified default Office skills without replacing a personal installation."""

from dataclasses import dataclass
from uuid import UUID

from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.agent_runtime.personal_sandbox_document import BUNDLED_DOCUMENT_HASHES as HASHES
from app.authz.agent_delegations import added_keys, lock_delegations, sync_agent_delegations
from app.authz.moldy_documents import (
    allowed,
    approved_links,
    matches_tree,
    replacement_pin,
    sources,
    verified,
)
from app.authz.org_context import OrgContext
from app.authz.scoping import private_scope_predicate
from app.authz.service import AuthzService
from app.exceptions import AppError
from app.models.marketplace import MarketplaceInstallation, MarketplaceItem, MarketplaceVersion
from app.models.moldy import MoldyProfile
from app.models.skill import AgentSkillLink, Skill
from app.models.user import User


def assigned(profile: MoldyProfile) -> set[str]:
    return set((profile.bundle_version or "").split(",")) & HASHES.keys()


def complete(profile: MoldyProfile) -> bool:
    return assigned(profile) == HASHES.keys()


@dataclass(frozen=True)
class AutomaticDecision:
    decision_digest: str
    report_digest: str
    confirmed: bool = False


async def inspect_bundle(db, ctx, authz, actor, item, version, agent_id):

    from app.skills.intake import evidence, policy, workflow
    from app.skills.intake import sources as intake

    rules = await policy.current(db, ctx.tenant_id)
    if (
        rules.mode != "enforce"
        or not rules.accepts("marketplace")
        or rules.execution_stopped
        or rules.stopped
    ):
        return None
    key = f"moldy-default/{version.id}/{rules.version}"
    raw, candidate, ref, review, _ = await intake.market(
        db,
        ctx,
        actor,
        authz,
        intake.Market(item_id=item.id, version_id=version.id),
        key=key,
        managed_agent_id=agent_id,
    )
    if review or ref.get("previous_id"):
        return None
    key += "/" + ref["platform_inspection"]
    row = await workflow.submit(
        db, ctx, key, "marketplace", raw, ref=ref, external=candidate, commit_now=False
    )
    if row.state != "ready" or row.content_hash != HASHES[item.slug]:
        return None
    row = await workflow.load(db, ctx, row.id, lock=True)
    report = await evidence.inspection(db, row)
    outcome = evidence.decision(row, report, rules)
    if outcome["decision"] != "allow":
        return None
    proof = AutomaticDecision(outcome["decision_digest"], report.report_digest)
    result, created = await workflow.confirm(
        db, ctx, row, proof, authz, actor, commit_now=False, managed_agent_id=agent_id
    )
    return UUID(result["skill_id"]), created, evidence.stage(row).parent


async def _refresh_assignments(db, ctx, profile, actor, authz):
    from app.models.approval_request import ApprovalRequest
    from app.models.conversation_run import ConversationRun

    agent = profile.agent_id
    if await db.scalar(
        select(ConversationRun.id)
        .where(
            private_scope_predicate(ConversationRun, ctx),
            ConversationRun.agent_id == agent,
            ConversationRun.is_active.is_(True),
        )
        .limit(1)
    ):
        return
    if await db.scalar(
        select(ApprovalRequest.id)
        .join(ConversationRun, ConversationRun.id == ApprovalRequest.run_id)
        .where(
            private_scope_predicate(ConversationRun, ctx),
            ConversationRun.agent_id == agent,
            ApprovalRequest.status == "pending",
        )
        .limit(1)
    ):
        return
    links = await db.scalars(
        select(AgentSkillLink)
        .where(AgentSkillLink.agent_id == agent)
        .with_for_update(of=AgentSkillLink)
        .execution_options(populate_existing=True)
    )
    for link in links:
        try:
            config = await replacement_pin(db, ctx, profile, link, actor, authz, lock=True)
        except (AppError, HTTPException):
            continue
        if config:
            link.config = config


async def provision(
    db: AsyncSession,
    ctx: OrgContext,
    profile: MoldyProfile,
    authz: AuthzService,
    *,
    refresh: bool = False,
):
    from app.dependencies import CurrentUser

    done = assigned(profile)
    items = (
        await db.execute(
            sources()
            .where(
                MarketplaceItem.latest_version_id == MarketplaceVersion.id,
                MarketplaceItem.slug.not_in(done),
            )
            .order_by(MarketplaceItem.id)
        )
    ).all()
    if not items and not refresh:
        return [], []
    await lock_delegations(db, ctx)
    owner = await db.get_one(User, ctx.user_id)
    actor = CurrentUser(
        id=owner.id, email=owner.email, name=owner.name, is_super_user=owner.is_super_user
    )
    if refresh and done:
        await _refresh_assignments(db, ctx, profile, actor, authz)
    cleanup = []
    changes = []
    attached = []
    for item, version in items:
        if item.slug in done or not await matches_tree(version.storage_path, ctx, item.slug):
            continue
        existing = (
            await db.scalars(
                select(MarketplaceInstallation).where(
                    private_scope_predicate(MarketplaceInstallation, ctx),
                    MarketplaceInstallation.item_id == item.id,
                )
            )
        ).all()
        if existing:
            if (
                len(existing) != 1
                or existing[0].install_status != "active"
                or existing[0].version_id != version.id
            ):
                continue
            skill_id = existing[0].installed_skill_id
        else:
            if not await allowed(db, ctx, item.id, item.slug) or await db.scalar(
                select(Skill.id).where(private_scope_predicate(Skill, ctx), Skill.slug == item.slug)
            ):
                continue
            try:
                async with db.begin_nested():
                    result = await inspect_bundle(
                        db, ctx, authz, actor, item, version, profile.agent_id
                    )
            except (AppError, HTTPException):
                continue
            if not result:
                continue
            skill_id, created, stage = result
            if created:
                changes.append(created)
            cleanup.append(stage)
        if not skill_id or await db.get(AgentSkillLink, (profile.agent_id, skill_id)):
            continue
        config = await verified(db, ctx, skill_id)
        if not config:
            continue
        db.add(
            AgentSkillLink(
                agent_id=profile.agent_id,
                skill_id=skill_id,
                config=config,
                delegated_by=ctx.user_id,
            )
        )
        attached.append(skill_id)
        done.add(item.slug)
    if attached:
        profile.bundle_version = ",".join(sorted(done))
        await db.flush()
        changes.append(
            await sync_agent_delegations(
                db, ctx, profile.agent_id, added=await added_keys(db, skill_ids=attached)
            )
        )
    return changes, cleanup


async def document_skills(
    db: AsyncSession, ctx: OrgContext, profile: MoldyProfile, authz: AuthzService
):
    from app.authz import registration
    from app.authz.marketplace_access import item_gate
    from app.config import settings
    from app.dependencies import CurrentUser
    from app.models.skill_intake import SkillIntake
    from app.schemas.moldy import DocumentSkill
    from app.services.execution_contract.identity import digest
    from app.skills.intake import catalog, evidence, policy

    links = (await db.scalars(select(AgentSkillLink).filter_by(agent_id=profile.agent_id))).all()
    accepted = await approved_links(db, ctx, links)
    installed = {link.config["moldy_default"]["slug"] for link in accepted}
    originals = (
        await db.execute(
            sources().where(MarketplaceItem.latest_version_id == MarketplaceVersion.id)
        )
    ).all()
    owner = await db.get_one(User, ctx.user_id)
    actor = CurrentUser(
        id=owner.id, email=owner.email, name=owner.name, is_super_user=owner.is_super_user
    )
    gate = item_gate(db, authz, ctx, actor, "can_install")
    versions = {item.slug: (item, version.id) for item, version in originals}
    repairable = set()
    for link in links:
        if link.skill and link.skill.slug not in installed:
            try:
                if await replacement_pin(db, ctx, profile, link, actor, authz):
                    repairable.add(link.skill.slug)
            except (AppError, HTTPException):
                continue
    result = []
    for slug, tree in HASHES.items():
        item = DocumentSkill.model_validate({"format": slug.split("-")[0], "state": "unavailable"})
        result.append(item)
        if slug in installed:
            item.state = "linked"
            continue
        if slug in repairable:
            item.state = "pending"
            continue
        if slug not in versions or slug in assigned(profile):
            continue
        source, version_id = versions[slug]
        try:
            if not await allowed(db, ctx, source.id, slug):
                item.state = "restricted"
                continue
            if gate:
                await gate(source.id, source)
            await registration.admit(db, ctx, "skill")
        except (AppError, HTTPException):
            item.state = "restricted"
            continue
        try:
            rules = await policy.current(db, ctx.tenant_id)
            if (
                not rules.accepts("marketplace")
                or rules.execution_stopped
                or rules.stopped
                or rules.mode != "enforce"
            ):
                item.state = "restricted"
                continue
            inspection_id = await catalog.require_original(db, version_id, tree)
            key = f"moldy-default/{version_id}/{rules.version}/{inspection_id}"
            row = await db.scalar(
                select(SkillIntake).filter_by(**evidence.scope(ctx), key=digest(["submit", key]))
            )
            if row is None:
                existing = await db.scalar(
                    select(Skill.id).where(private_scope_predicate(Skill, ctx), Skill.slug == slug)
                )
                if not existing or await verified(db, ctx, existing):
                    item.state = "pending"
            elif row.state == "inspecting":
                item.state = "inspecting"
            elif row.state in ("awaiting_review", "approved"):
                item.state = "review"
            elif row.state == "ready":
                report = await evidence.inspection(db, row)
                decision = evidence.decision(row, report, rules)
                if decision["decision"] == "allow":
                    item.state = "pending"
                elif decision["decision"] in ("review", "confirm"):
                    item.state = "review" if settings.skill_sandbox_enabled else "sandbox"
        except AppError:
            continue
    return result
