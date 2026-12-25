from __future__ import annotations

from fastapi import Request
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.authz.catalog_scope import installation_child_scope_predicate
from app.authz.org_context import OrgContext
from app.authz.scoping import private_scoped
from app.dependencies import CurrentUser
from app.marketplace import origin_service
from app.marketplace.schemas import (
    MarketplaceInstallationSummary,
    ResourcePublicationSummaryOut,
)
from app.models.marketplace import MarketplaceInstallation
from app.models.skill import Skill
from app.models.skill_revision import SkillRevision
from app.schemas.resource_view_context import ResourceViewContext
from app.schemas.skill import SkillResponse
from app.services import skill_revision_audit
from app.services.skill_response_enrichment import (
    agent_link_counts_by_skill,
    build_skill_quality_map,
)


async def record_skill_audit(
    db: AsyncSession,
    *,
    user: CurrentUser,
    request: Request,
    action: str,
    skill: Skill,
    metadata: dict[str, object] | None = None,
) -> None:
    await skill_revision_audit.record_change_event(
        db,
        user,
        owner_id=skill.user_id,
        action=action,
        target_type="skill",
        target_id=skill.id,
        target_name=skill.name,
        request=request,
        metadata={
            "kind": skill.kind,
            "slug": skill.slug,
            "version": skill.version,
            "size_bytes": skill.size_bytes,
            **(metadata or {}),
        },
    )


async def serialize_skill(
    db: AsyncSession, skill: Skill, access: ResourceViewContext
) -> SkillResponse:
    user = access.user
    context = access.context
    origin = origin_service.derive_origin_summary_for_skill(skill, user)
    publication = await origin_service.derive_publication_summary_for_skill(db, skill, context)
    response = SkillResponse.model_validate(skill)
    quality = (await build_skill_quality_map(db, context=context, skills=[skill])).get(skill.id)
    if quality is not None:
        response.latest_evaluation_summary = quality.latest_evaluation_summary
        response.health = quality.health
    link_counts = await agent_link_counts_by_skill(db, context=context, skill_ids=[skill.id])
    response.used_by_count = link_counts.get(skill.id, 0)
    response.origin_summary = origin
    response.publication_summary = publication
    response.installation = await _derive_installation(db, skill, context)
    response.is_owner = skill.user_id == context.user_id
    return response


async def serialize_skills(
    db: AsyncSession,
    skills: list[Skill],
    access: ResourceViewContext,
) -> list[SkillResponse]:
    user = access.user
    context = access.context
    publications = await origin_service.bulk_derive_publication_summaries_for_skills(
        db, skills, context
    )
    installations = await origin_service.bulk_derive_skill_installation_summaries(
        db, skills, context
    )
    quality_by_skill = await build_skill_quality_map(db, context=context, skills=skills)
    link_counts = await agent_link_counts_by_skill(
        db, context=context, skill_ids=[skill.id for skill in skills]
    )
    responses: list[SkillResponse] = []
    for skill in skills:
        response = SkillResponse.model_validate(skill)
        quality = quality_by_skill.get(skill.id)
        if quality is not None:
            response.latest_evaluation_summary = quality.latest_evaluation_summary
            response.health = quality.health
        response.used_by_count = link_counts.get(skill.id, 0)
        response.origin_summary = origin_service.derive_origin_summary_for_skill(skill, user)
        response.publication_summary = publications.get(
            skill.id,
            ResourcePublicationSummaryOut(state="not_published"),
        )
        response.installation = installations.get(skill.id)
        response.is_owner = skill.user_id == context.user_id
        responses.append(response)
    return responses


async def record_revision_create_audits(
    db: AsyncSession,
    *,
    user: CurrentUser,
    request: Request,
    baseline: SkillRevision | None,
    revision: SkillRevision,
) -> None:
    if baseline is not None:
        await skill_revision_audit.record_revision_create_audit(
            db,
            user=user,
            request=request,
            revision=baseline,
        )
    await skill_revision_audit.record_revision_create_audit(
        db,
        user=user,
        request=request,
        revision=revision,
    )


async def _derive_installation(
    db: AsyncSession,
    skill: Skill,
    context: OrgContext,
) -> MarketplaceInstallationSummary | None:
    if skill.source_marketplace_item_id is None:
        return None
    stmt = private_scoped(
        select(MarketplaceInstallation).where(
            MarketplaceInstallation.installed_skill_id == skill.id,
            installation_child_scope_predicate(context),
        ),
        MarketplaceInstallation,
        context,
    ).limit(1)
    row = (await db.execute(stmt)).scalar_one_or_none()
    if row is None:
        return None
    return MarketplaceInstallationSummary(
        installed=row.install_status != "uninstalled",
        installation_id=row.id,
        installed_resource_id=row.installed_skill_id,
        status=row.install_status,  # type: ignore[arg-type]
        update_available=False,
        dirty=bool(row.is_dirty or skill.is_dirty),
    )
