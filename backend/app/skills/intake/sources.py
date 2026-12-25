"""Resolve publisher and builder versions under the caller's current authority."""

from typing import Literal
from uuid import UUID

from pydantic import BaseModel
from sqlalchemy import select

from app.authz.marketplace_access import item_gate
from app.authz.marketplace_lifecycle import install_caps, installation_created
from app.authz.scoping import private_scoped
from app.authz.skill_access import authorize_builder_target, skill_created
from app.exceptions import AppError
from app.marketplace import install_service
from app.marketplace.dependency_plans import conflict, require_evidence
from app.marketplace.install.common import _existing_installation, _resolve_version, _slugify
from app.marketplace.install.skill import _install_skill_item, _overwrite_skill_installation
from app.marketplace.install.snapshot import _copy_snapshot
from app.marketplace.schemas import InstallMarketplaceItemIn, ReviewedPaths
from app.models.skill import Skill
from app.models.skill_builder_session import JsonValue
from app.schemas.skill_builder import SkillBuilderStatus
from app.services import (
    skill_builder_confirmation as builder,
)
from app.services import (
    skill_builder_service,
    skill_revision_mutations,
)
from app.services.execution_contract.identity import digest
from app.services.skill_builder_confirmation import (
    _draft_zip_bytes,
    _load_source_skill,
    _parse_draft,
)
from app.skills.intake.evidence import Candidate
from app.skills.package_hash import digest_package_files, manifest
from app.skills.staging import staging

from . import workflow as flow
from .evidence import files, verify
from .owner_check import replacing


class Market(BaseModel):
    review: ReviewedPaths | None = None
    item_id: UUID
    version_id: UUID
    installation_id: UUID | None = None
    install_mode: Literal["new_copy", "reuse_or_update", "overwrite_existing"] = "reuse_or_update"


class Builder(BaseModel):
    session_id: UUID
    version: str
    workspace: bool = False


async def market(
    db,
    ctx,
    user,
    authz,
    data: Market,
    *,
    apply=None,
    key=None,
    managed_agent_id: UUID | None = None,
):
    if managed_agent_id is not None and (
        user.id != ctx.user_id
        or data.install_mode != "reuse_or_update"
        or data.review
        or data.installation_id
    ):
        raise flow.conflict()
    gate = item_gate(
        db,
        authz,
        ctx,
        user,
        "can_install",
        then=install_caps(authz, ctx) if managed_agent_id is None else None,
    )
    item = await install_service.installable_source(db, data.item_id, ctx, user, gate)
    if item.resource_type != "skill":
        raise AppError("not_found", "스킬을 찾을 수 없습니다.", 404)
    await install_service.lock_marketplace_item_install(db, item_id=item.id)
    item = await install_service.recheck_locked_source(db, item, ctx, user, gate)
    version = await _resolve_version(db, item=item, version_id=data.version_id)
    review = await require_evidence(
        db, ctx, version, data.review or ReviewedPaths(), data.installation_id, intake=True
    )
    assignment = None
    if managed_agent_id is not None:
        from app.authz.moldy_documents import authorize_assignment

        if review:
            raise flow.conflict()
        assignment = await authorize_assignment(db, ctx, managed_agent_id, item.id, version.id)
    if review:
        root = review.root()
        if apply and root.intake_id != apply.id:
            raise conflict()
        if not apply and root.intake_id:
            from app.models.skill_intake import SkillIntake

            existing_key = await db.scalar(select(SkillIntake.key).filter_by(id=root.intake_id))
            if existing_key != digest(["submit", key]):
                raise conflict()
    existing = await _existing_installation(
        db, item=item, user=user, context=ctx, installation_id=data.installation_id
    )
    if assignment and existing:
        raise flow.conflict("installation_changed")
    if (data.install_mode == "overwrite_existing" and not existing) or (
        data.installation_id and (not existing or data.installation_id != existing.id)
    ):
        raise flow.conflict("installation_changed")
    old = None
    if existing and data.install_mode != "new_copy":
        old = await db.scalar(
            private_scoped(select(Skill).filter_by(id=existing.installed_skill_id), Skill, ctx)
            .with_for_update()
            .execution_options(populate_existing=True)
        )
        if not old:
            raise flow.conflict()
    ref = {
        "market": data.model_dump(mode="json", exclude_none=True),
        "previous": str(old.current_revision_id) if old else None,
        "prior_hash": old.content_hash if old else None,
        "previous_id": str(old.id) if old else None,
        "commit": version.source_commit,
        **await replacing(db, old),
    }
    if not apply or "market_version" in apply.source_ref:
        ref["market_version"] = version.version_label
        if old and existing:
            ref["installed_id"] = str(existing.id)
    if old and existing and data.install_mode == "reuse_or_update":
        if existing.version_id != version.id:
            raise flow.conflict("update_required")
        await verify(db, ctx, old, required=True)
        candidate = old
        entries = files(old)
    else:
        payload = version.payload or {}
        name = old.name if old else payload.get("name") or item.name
        if data.install_mode == "new_copy":
            suffix = digest(["market-copy", str(item.id), key])[:10]
            name = apply.source_ref["name"] if apply else f"{name[:134]}-copy-{suffix}"
        candidate = Candidate(
            name=name,
            slug=old.slug if old else _slugify(name),
            description=item.description,
            version=payload.get("version"),
            execution_profile=version.execution_profile,
            credential_requirements=version.credential_requirements,
            package_metadata=payload,
        )
        with staging(ctx.tenant_id) as root:
            await _copy_snapshot(version, root / "snapshot", ctx.tenant_id)
            entries = list(manifest(root / "snapshot"))
    if item.is_system:
        from .catalog import require_original

        ref["platform_inspection"] = await require_original(
            db, version.id, digest_package_files(entries)
        )
    if assignment and (
        candidate.name != item.slug
        or digest_package_files(entries) != assignment["sha256"]
        or (apply and apply.content_hash != assignment["sha256"])
    ):
        raise flow.conflict()
    if not apply:
        return flow.pack(entries), candidate, ref, review, None
    if any(apply.source_ref.get(k) != v for k, v in ref.items()):
        raise flow.conflict()
    if old and existing and data.install_mode == "reuse_or_update":
        return old, None, {"marketplace_installation_id": str(existing.id)}, review, existing
    if old and existing:
        parent = await skill_revision_mutations.prepare_mutation_parent(
            db, skill=old, user_id=user.id
        )
        result = await _overwrite_skill_installation(
            db, installation=existing, item=item, latest=version, user=user, context=ctx, skill=old
        )
        await skill_revision_mutations.create_manual_revision(
            db,
            skill=old,
            user_id=user.id,
            operation="marketplace_update",
            replace_requirements=review is not None,
            parent_revision_id=parent.parent_revision_id,
        )
        skill = old
        change = None
    else:
        result = await _install_skill_item(
            db,
            item=item,
            version=version,
            user=user,
            context=ctx,
            body=InstallMarketplaceItemIn(
                version_id=version.id, install_mode="new_copy", name_override=candidate.name
            ),
        )
        skill = await db.get(Skill, result.installed_skill_id)
        metadata: dict[str, JsonValue] = dict(ref)
        if assignment:
            metadata["moldy_assignment"] = dict[str, JsonValue](assignment)
        await skill_revision_mutations.create_initial_revision(
            db,
            skill=skill,
            user_id=user.id,
            metadata_json=metadata,
        )
        change = await installation_created(db, authz, ctx, result)
    await flow.prepare_skill_evaluation_set_best_effort(
        db=db,
        skill=skill,
        user_id=user.id,
        source_kind="marketplace_import",
        allow_llm_generation=False,
    )
    return skill, change, {"marketplace_installation_id": str(result.id)}, review, result


async def draft(db, ctx, authz, data: Builder, *, apply=None):
    session = await skill_builder_service.get_session(db, data.session_id, ctx)
    if not session:
        raise AppError("not_found", "초안을 찾을 수 없습니다.", 404)
    await authorize_builder_target(db, authz, ctx, session.source_skill_id)
    if (
        session.status != SkillBuilderStatus.REVIEW.value
        or data.version != session.updated_at.isoformat()
    ):
        raise flow.conflict()
    draft = _parse_draft(session.draft_package)
    slug = await builder.unique_skill_slug(
        db, context=ctx, requested=draft.slug, exclude_skill_id=session.source_skill_id
    )
    source = (
        await _load_source_skill(db, session=session, context=ctx)
        if session.source_skill_id
        else None
    )
    if source is not None and source.content_hash != session.base_content_hash:
        raise AppError(
            "SOURCE_SKILL_CHANGED",
            "원본 스킬이 변경되었습니다. 최신 버전에서 다시 시작하세요.",
            409,
        )
    ref = {
        "builder": data.model_dump(mode="json"),
        "draft_digest": digest(session.draft_package),
        "previous": str(source.current_revision_id) if source else None,
        "prior_hash": source.content_hash if source else None,
        **await replacing(db, source),
    }
    if not apply:
        raw = _draft_zip_bytes(session, draft, slug=slug, zip_from_workspace=data.workspace)
        return (
            raw,
            Candidate(
                name=draft.name,
                slug=slug,
                execution_profile=draft.execution_profile,
                credential_requirements=draft.credential_requirements,
            ),
            ref,
        )
    if any(apply.source_ref.get(k) != v for k, v in ref.items()):
        raise flow.conflict()
    await db.refresh(session, with_for_update=True)
    if (
        session.status != SkillBuilderStatus.REVIEW.value
        or digest(session.draft_package) != ref["draft_digest"]
    ):
        raise flow.conflict()
    session.status = SkillBuilderStatus.CONFIRMING.value
    await db.flush()
    skill = await builder.confirm_builder_session(
        db, session, context=ctx, zip_from_workspace=data.workspace, inspected=True
    )
    change = await skill_created(db, authz, skill) if not source else None
    return skill, change, {"draft_id": str(session.id)}
