from __future__ import annotations

from datetime import UTC, datetime
from functools import partial
from typing import Any, assert_never

from anyio.to_thread import run_sync
from pydantic import ValidationError
from sqlalchemy.ext.asyncio import AsyncSession

from app.authz.org_context import OrgContext
from app.models.skill import Skill
from app.models.skill_builder_session import SkillBuilderSession
from app.schemas.skill_builder import SkillBuilderMode, SkillBuilderStatus, SkillDraftPackage
from app.services import skill_revision_mutations, skill_revision_service
from app.services.skill_builder_changelog import build_revision_changelog
from app.services.skill_builder_errors import (
    SkillBuilderConflictError,
    SkillBuilderSourceSkillNotFound,
    SkillBuilderValidationError,
)
from app.services.skill_builder_evaluations import (
    BuilderEvaluationPayload,
    extract_builder_evaluation_payload,
    persist_builder_evaluation_records,
    validate_builder_evaluation_target,
)
from app.services.skill_builder_mutation_scope import (
    SkillBuilderMutationTarget,
    load_mutation_session,
    require_session_workspace,
)
from app.services.skill_builder_package_storage import package_metadata, replace_skill_storage
from app.services.skill_builder_slug import unique_skill_slug
from app.services.skill_locks import lock_skill_for_mutation
from app.skills import service as skill_service
from app.skills.creation import PackageSkillCreation
from app.skills.package_builder import build_skill_zip_bytes
from app.skills.validator import validate_draft_package


def _draft_zip_bytes(
    session: SkillBuilderSession,
    draft: SkillDraftPackage,
    *,
    slug: str,
    zip_from_workspace: bool,
) -> bytes:
    """확정할 zip 소스 선택 (Phase 1.5).

    빌더 챗 finalize 경로(``zip_from_workspace=True``)는 워크스페이스 디스크가
    source of truth — text 어댑터(``draft.files``)가 싣지 못하는 바이너리 asset을
    바이트 그대로 포함한다. REST ``/confirm``은 클라이언트가 게시한
    ``draft_package``가 계약이므로 기존 text zip 경로를 유지한다(워크스페이스
    디스크와 게시된 드래프트가 다를 수 있다).
    """

    from app.services import skill_draft_workspace as workspace

    if zip_from_workspace and session.draft_workspace_path:
        return workspace.build_workspace_zip_bytes(session.draft_workspace_path, slug=slug)
    return build_skill_zip_bytes(slug=slug, files=draft.files)


async def _merge_workspace_binary_secret_issues(
    validation_result: dict[str, Any],
    storage_path: str,
    *,
    known_paths: set[str],
) -> None:
    """디스크 zip에는 실리지만 text 어댑터 스캔엔 안 잡히는 파일(널바이트 등)의
    secret 검출을 검증 결과에 합류시킨다 — 기존 게이트 계약(SECRET_DETECTED,
    ``secret_scan_blocked`` 감사)이 그대로 작동한다 (Phase 1.5 리뷰 갭).

    스캔은 디스크 순회+IO라 zip 빌드와 대칭으로 스레드에서 돌린다.
    ``known_paths``는 이미 메모리에 있는 ``draft.files``에서 파생 — 워크스페이스
    full-read를 중복하지 않는다 (R2 리뷰).
    """

    from app.services import skill_draft_workspace as workspace

    extra = await run_sync(
        partial(workspace.binary_secret_scan_issues, storage_path, known_paths=known_paths)
    )
    if not extra:
        return
    validation_result["issues"] = [*(validation_result.get("issues") or []), *extra]
    validation_result["error_count"] = int(validation_result.get("error_count") or 0) + len(extra)
    validation_result["valid"] = False


async def confirm_builder_session(
    db: AsyncSession,
    session: SkillBuilderSession,
    *,
    context: OrgContext,
    zip_from_workspace: bool = False,
    inspected: bool = False,
) -> Skill:
    if not inspected:
        from app.skills.intake.evidence import legacy_write

        await legacy_write(db, context)
    session = await load_mutation_session(db, SkillBuilderMutationTarget(session.id, context))
    require_session_workspace(session)
    user_id = context.user_id
    draft = _parse_draft(session.draft_package)
    validation_result = validate_draft_package(
        files=draft.files,
        credential_requirements=draft.credential_requirements,
        execution_profile=draft.execution_profile,
    )
    if zip_from_workspace and session.draft_workspace_path:
        await _merge_workspace_binary_secret_issues(
            validation_result,
            session.draft_workspace_path,
            known_paths={f.path for f in draft.files},
        )
    if validation_result["error_count"] > 0:
        session.validation_result = validation_result
        session.status = SkillBuilderStatus.REVIEW.value
        await db.flush()
        raise SkillBuilderValidationError(validation_result)

    session.validation_result = validation_result
    session.compatibility_result = validation_result.get("compatibility_result")
    try:
        evaluation_payload = extract_builder_evaluation_payload(draft, session.eval_result)
    except SkillBuilderValidationError as exc:
        session.validation_result = exc.result
        session.status = SkillBuilderStatus.REVIEW.value
        await db.flush()
        raise

    mode = SkillBuilderMode(session.mode)
    match mode:
        case SkillBuilderMode.CREATE:
            skill = await _confirm_create(
                db,
                session=session,
                draft=draft,
                context=context,
                evaluation_payload=evaluation_payload,
                zip_from_workspace=zip_from_workspace,
            )
        case SkillBuilderMode.IMPROVE:
            skill = await _confirm_improve(
                db,
                session=session,
                draft=draft,
                context=context,
                evaluation_payload=evaluation_payload,
                zip_from_workspace=zip_from_workspace,
            )
        case unreachable:
            assert_never(unreachable)

    await persist_builder_evaluation_records(
        db,
        user_id=user_id,
        skill=skill,
        payload=evaluation_payload,
    )
    session.status = SkillBuilderStatus.COMPLETED.value
    session.finalized_skill_id = skill.id
    session.updated_at = skill.last_modified_at
    await db.flush()
    return skill


async def _validated_slug(
    db: AsyncSession,
    *,
    session: SkillBuilderSession,
    draft: SkillDraftPackage,
    context: OrgContext,
    payload: BuilderEvaluationPayload | None,
    source: Skill | None = None,
) -> str:
    slug = await unique_skill_slug(
        db, context=context, requested=draft.slug, exclude_skill_id=source.id if source else None
    )
    try:
        await validate_builder_evaluation_target(
            db, context=context, slug=slug, payload=payload, source=source
        )
    except SkillBuilderValidationError as exc:
        session.validation_result = exc.result
        session.status = SkillBuilderStatus.REVIEW.value
        await db.flush()
        raise
    return slug


async def _confirm_create(
    db: AsyncSession,
    *,
    session: SkillBuilderSession,
    draft: SkillDraftPackage,
    context: OrgContext,
    evaluation_payload: BuilderEvaluationPayload | None,
    zip_from_workspace: bool,
) -> Skill:
    user_id = context.user_id
    changelog = build_revision_changelog(
        mode=SkillBuilderMode.CREATE,
        base_snapshot=session.base_snapshot,
        draft=draft,
        provided=session.changelog_draft,
    )
    slug = await _validated_slug(
        db, session=session, context=context, draft=draft, payload=evaluation_payload
    )
    zip_bytes = await run_sync(
        partial(_draft_zip_bytes, session, draft, slug=slug, zip_from_workspace=zip_from_workspace)
    )
    skill = await skill_service.create_package_skill(
        db,
        PackageSkillCreation(zip_bytes=zip_bytes, name_override=draft.name, slug_override=slug),
        context,
    )
    skill.credential_requirements = list(draft.credential_requirements) or None
    skill.execution_profile = dict(draft.execution_profile) or None
    skill.source_kind = "user"
    skill.origin_kind = "created_by_me"
    await skill_revision_service.create_revision_for_skill(
        db,
        skill=skill,
        user_id=user_id,
        operation="builder_create",
        source_session_id=session.id,
        compatibility_result=session.compatibility_result,
        changelog_summary=changelog.summary,
        changelog_items=changelog.items,
    )
    return skill


async def _confirm_improve(
    db: AsyncSession,
    *,
    session: SkillBuilderSession,
    draft: SkillDraftPackage,
    context: OrgContext,
    evaluation_payload: BuilderEvaluationPayload | None,
    zip_from_workspace: bool,
) -> Skill:
    user_id = context.user_id
    skill = await _load_source_skill(db, session=session, context=context)
    skill = await lock_skill_for_mutation(db, skill=skill)
    if skill.content_hash != session.base_content_hash:
        session.status = SkillBuilderStatus.REVIEW.value
        session.error_message = "SOURCE_SKILL_CHANGED"
        await db.flush()
        raise SkillBuilderConflictError(
            base_content_hash=session.base_content_hash,
            current_content_hash=skill.content_hash,
        )

    slug = await _validated_slug(
        db, session=session, context=context, draft=draft, payload=evaluation_payload, source=skill
    )
    revision_parent = await skill_revision_mutations.prepare_mutation_parent(
        db,
        skill=skill,
        user_id=user_id,
    )
    changelog = build_revision_changelog(
        mode=SkillBuilderMode.IMPROVE,
        base_snapshot=session.base_snapshot,
        draft=draft,
        provided=session.changelog_draft,
    )
    zip_bytes = await run_sync(
        partial(_draft_zip_bytes, session, draft, slug=slug, zip_from_workspace=zip_from_workspace)
    )
    replacement = await run_sync(
        partial(
            replace_skill_storage,
            skill_id=skill.id,
            tenant_id=skill.tenant_id,
            current_kind=skill.kind,
            current_storage_path=skill.storage_path,
            zip_bytes=zip_bytes,
        )
    )
    skill.name = draft.name
    skill.slug = slug
    skill.description = replacement.info.description or draft.description
    skill.kind = "package"
    skill.storage_path = replacement.storage_path
    skill.content_hash = replacement.content_hash
    skill.size_bytes = replacement.info.total_bytes
    skill.version = replacement.info.version
    skill.package_metadata = package_metadata(replacement.info, skill.name)
    skill.credential_requirements = list(draft.credential_requirements) or None
    skill.execution_profile = dict(draft.execution_profile) or None
    skill.is_dirty = True
    skill.last_modified_at = _now()
    await db.flush()
    await skill_revision_service.create_revision_for_skill(
        db,
        skill=skill,
        user_id=user_id,
        operation="builder_improvement",
        source_session_id=session.id,
        parent_revision_id=revision_parent.parent_revision_id,
        compatibility_result=session.compatibility_result,
        changelog_summary=changelog.summary,
        changelog_items=changelog.items,
    )
    return skill


async def _load_source_skill(
    db: AsyncSession,
    *,
    session: SkillBuilderSession,
    context: OrgContext,
) -> Skill:
    if session.source_skill_id is None:
        raise SkillBuilderSourceSkillNotFound("source skill is required")
    skill = await skill_service.get_skill(db, session.source_skill_id, context)
    if skill is None:
        raise SkillBuilderSourceSkillNotFound("source skill not found")
    return skill


def _parse_draft(raw: dict[str, Any] | None) -> SkillDraftPackage:
    if raw is None:
        raise SkillBuilderValidationError(
            _draft_error_result("DRAFT_PACKAGE_MISSING", "Draft package is required.")
        )
    try:
        return SkillDraftPackage.model_validate(raw)
    except ValidationError as exc:
        raise SkillBuilderValidationError(
            _draft_error_result("DRAFT_PACKAGE_INVALID", str(exc))
        ) from exc


def _draft_error_result(code: str, message: str) -> dict[str, Any]:
    return {
        "valid": False,
        "error_count": 1,
        "warning_count": 0,
        "info_count": 0,
        "issues": [{"code": code, "severity": "error", "path": None, "message": message}],
    }


def _now() -> datetime:
    return datetime.now(UTC).replace(tzinfo=None)
