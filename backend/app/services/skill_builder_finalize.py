"""빌더 챗 finalize 오케스트레이션 (M5, 스펙 AD-3).

``finalize_skill`` 도구가 승인 후 호출한다. v1 confirm 플로우를 최대 재사용:
워크스페이스 → ``SkillDraftPackage`` → ``save_draft_package``(REVIEW) →
``claim_for_confirming`` → ``confirm_builder_session``(검증 재실행 + secret
scan + 생성/개선 + 리비전 + eval 수거). 감사 어휘도 v1 계승
(``skill_builder.confirm_create``/``apply_improvement``/``apply_conflict``/
``secret_scan_blocked`` + ``skill_revision.create``).
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import uuid
from typing import Any

from sqlalchemy import update
from sqlalchemy.ext.asyncio import AsyncSession

from app.authz.org_context import OrgContext
from app.authz.private_actor import PrivateResourceActor, resolve_private_actor
from app.authz.scoping import private_scope_predicate
from app.database import async_session, tenant_session
from app.dependencies import CurrentUser
from app.models.skill_builder_session import SkillBuilderSession
from app.models.user import User
from app.routers.skill_builder_audit import (
    confirm_audit_metadata,
    secret_scan_audit_metadata,
)
from app.schemas.skill_builder import SkillBuilderMode, SkillBuilderStatus
from app.services import audit_service, skill_builder_service
from app.services import skill_draft_workspace as workspace
from app.services.skill_builder_errors import (
    SkillBuilderConflictError,
    SkillBuilderSourceSkillNotFound,
    SkillBuilderValidationError,
)
from app.services.skill_builder_mutation_scope import SkillBuilderMutationTarget
from app.services.skill_revision_audit import record_revision_create_audit
from app.skills.packager import PackageError

logger = logging.getLogger(__name__)

SKILL_DETAIL_DEEPLINK = "/skills/{skill_id}/source"


async def finalize_draft_session(
    db: AsyncSession,
    *,
    session_id: uuid.UUID,
    context: OrgContext,
) -> dict[str, Any]:
    """finalize 전체 플로우 실행 — 도구 결과로 쓸 dict 반환 (커밋 포함).

    성공: ``{skill_id, slug, name, content_hash, deeplink, validation_result}``.
    실패: ``{error_code, message, ...}`` — 에이전트가 사용자에게 설명한다.
    """

    await resolve_private_actor(
        db, PrivateResourceActor(context.user_id, context.org_id, context.tenant_id)
    )
    session = await skill_builder_service.get_session(db, session_id, context)
    if session is None:
        return _error("SESSION_NOT_FOUND", "builder session not found")

    if (
        session.status == SkillBuilderStatus.COMPLETED.value
        and session.finalized_skill_id is not None
    ):
        from app.skills import service as skill_service

        existing = await skill_service.get_skill(db, session.finalized_skill_id, context)
        if existing is not None:
            return _success(session, existing)

    if not session.draft_workspace_path:
        return _error("DRAFT_WORKSPACE_MISSING", "draft workspace is not attached")
    if session.draft_workspace_path != workspace.workspace_storage_path(session.id):
        return _error("SESSION_NOT_FOUND", "builder session not found")

    if session.status == SkillBuilderStatus.CONFIRMING.value:
        return _error("SESSION_CONFIRMING", "another finalize is already in progress")

    draft = workspace.build_draft_package(session.draft_workspace_path)
    await skill_builder_service.save_draft_package(
        db, SkillBuilderMutationTarget(session.id, context), draft.model_dump(mode="json")
    )
    await db.commit()

    from app.authz.runtime import runtime_authz
    from app.exceptions import AppError
    from app.skills.intake import policy, sources, workflow

    rules = await policy.current(db, context.tenant_id)
    if rules.mode == "enforce" or rules.stopped:
        await db.refresh(session)
        data = sources.Builder(
            session_id=session_id, version=session.updated_at.isoformat(), workspace=True
        )
        try:
            raw, candidate, ref = await sources.draft(db, context, runtime_authz(), data)
            row = await workflow.submit(
                db,
                context,
                f"builder/{session_id}/{data.version}",
                "builder",
                raw,
                ref=ref,
                external=candidate,
            )
        except AppError as exc:
            if exc.code == "SOURCE_SKILL_CHANGED":
                session.error_message = exc.code
                await _record_audit(
                    db,
                    actor=await _actor_for(db, context.user_id),
                    action="skill_builder.apply_conflict",
                    session=session,
                    outcome="denied",
                    metadata={"old_hash": session.base_content_hash},
                )
                await db.commit()
            return _error(exc.code, exc.message)
        return {"state": row.state, "intake_id": str(row.id), "deeplink": "/skills"}
    claimed = await skill_builder_service.claim_for_confirming(db, session.id, context)
    if not claimed:
        return _error("SESSION_CONFIRMING", "another finalize is already in progress")

    session = await skill_builder_service.get_session(db, session_id, context)
    if session is None:
        return _error("SESSION_NOT_FOUND", "builder session not found")

    actor = await _actor_for(db, context.user_id)
    try:
        skill = await skill_builder_service.confirm_session(
            db, session, context=context, zip_from_workspace=True
        )
    except SkillBuilderConflictError as exc:
        await _record_audit(
            db,
            actor=actor,
            action="skill_builder.apply_conflict",
            session=session,
            outcome="denied",
            metadata={
                "old_hash": exc.base_content_hash,
                "new_hash": exc.current_content_hash,
            },
        )
        await db.commit()
        return _error(
            "SOURCE_SKILL_CHANGED",
            "the source skill changed while this session was open; "
            "start a new improve session from the latest version",
        )
    except SkillBuilderValidationError as exc:
        if secret_scan_audit_metadata(exc.result) is not None:
            await _record_audit(
                db,
                actor=actor,
                action="skill_builder.secret_scan_blocked",
                session=session,
                outcome="denied",
                metadata=dict(secret_scan_audit_metadata(exc.result) or {}),
            )
        await db.commit()
        return {
            "error_code": "VALIDATION_FAILED",
            "message": "draft validation failed; fix the reported issues and retry",
            "session_id": str(session.id),
            "validation_result": exc.result,
        }
    except SkillBuilderSourceSkillNotFound:
        await db.rollback()
        await _release_confirming_claim(db, session_id, context)
        return _error("SOURCE_SKILL_NOT_FOUND", "source skill not found")
    except PackageError as exc:
        await db.rollback()
        await _release_confirming_claim(db, session_id, context)
        return _error("PACKAGE_INVALID", str(exc))
    except asyncio.CancelledError:
        with contextlib.suppress(Exception):
            await asyncio.shield(_release_confirming_claim(db, session_id, context))
        raise
    except Exception:
        await db.rollback()
        await _release_confirming_claim(db, session_id, context)
        raise

    await _record_audit(
        db,
        actor=actor,
        action=(
            "skill_builder.apply_improvement"
            if session.mode == SkillBuilderMode.IMPROVE.value
            else "skill_builder.confirm_create"
        ),
        session=session,
        outcome="success",
        metadata=dict(confirm_audit_metadata(session, skill)),
    )
    if skill.current_revision_id is not None:
        from app.models.skill_revision import SkillRevision

        revision = await db.get(SkillRevision, skill.current_revision_id)
        if revision is not None:
            await record_revision_create_audit(
                db,
                user=actor,
                request=None,  # type: ignore[arg-type] — 도구 경로: HTTP request 없음
                revision=revision,
            )
    await db.commit()
    await db.refresh(skill)
    return _success(session, skill)


def _success(session: SkillBuilderSession, skill: Any) -> dict[str, Any]:
    return {
        "session_id": str(session.id),
        "skill_id": str(skill.id),
        "slug": skill.slug,
        "name": skill.name,
        "content_hash": skill.content_hash,
        "version": skill.version,
        "mode": session.mode,
        "deeplink": SKILL_DETAIL_DEEPLINK.format(skill_id=skill.id),
        "validation_result": session.validation_result,
    }


async def _release_confirming_claim(
    _db: AsyncSession, session_id: uuid.UUID, context: OrgContext
) -> None:
    """post-claim 실패 시 CONFIRMING → REVIEW 복귀 (best-effort self-heal).

    자체 세션을 연다 — 취소(shield) 경로에서 요청 세션이 teardown돼도 복귀
    커밋이 완료되고, 조건부 UPDATE(claim과 대칭)라 원자적이다. 호출자 세션은
    rollback 상태 그대로 둔다. Original claim scope stays fixed even if the actor
    switches company or the session scope changes before recovery. This only
    releases status metadata; content execution still requires a fresh actor.
    """

    try:
        async with tenant_session(context, maker=async_session) as fresh:
            await fresh.execute(
                update(SkillBuilderSession)
                .where(
                    SkillBuilderSession.id == session_id,
                    private_scope_predicate(SkillBuilderSession, context),
                    SkillBuilderSession.status == SkillBuilderStatus.CONFIRMING.value,
                )
                .values(status=SkillBuilderStatus.REVIEW.value)
            )
            await fresh.commit()
    except Exception:
        logger.exception("failed to release confirming claim session=%s", session_id)


def _error(code: str, message: str) -> dict[str, Any]:
    return {"error_code": code, "message": message}


async def _actor_for(db: AsyncSession, user_id: uuid.UUID) -> CurrentUser:
    user = await db.get(User, user_id)
    email = user.email if user is not None else ""
    name = user.name if user is not None else ""
    return CurrentUser(id=user_id, email=email, name=name)


async def _record_audit(
    db: AsyncSession,
    *,
    actor: CurrentUser,
    action: str,
    session: SkillBuilderSession,
    outcome: str,
    metadata: dict[str, Any],
) -> None:
    await audit_service.record_self_event(
        db,
        actor,
        action=action,
        target_type="skill_builder_session",
        target_id=session.id,
        outcome=outcome,
        metadata={
            "session_id": str(session.id),
            "mode": session.mode,
            "source_skill_id": (str(session.source_skill_id) if session.source_skill_id else None),
            **metadata,
        },
    )
