"""Builder session CRUD, claims and catalogs (split from ``builder_service``)."""

from __future__ import annotations

import logging
import uuid
from typing import Any

from sqlalchemy import select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.agent_runtime.middleware_registry import get_middleware_registry, is_offered
from app.authz.builder_scope import private_builder_session, resolve_builder_actor
from app.authz.org_context import OrgContext
from app.authz.private_actor import (
    PrivateResourceActor,
    require_private_actor,
    resolve_private_actor,
)
from app.authz.scoping import private_scoped
from app.exceptions import AppError, ConflictError
from app.models.agent import Agent
from app.models.builder_session import BuilderSession
from app.schemas.builder import BuilderStatus

logger = logging.getLogger("app.services.builder_service")


# ---------------------------------------------------------------------------
# 세션 CRUD
# ---------------------------------------------------------------------------


async def create_session(
    db: AsyncSession,
    context: OrgContext,
    user_request: str,
    *,
    client_request_id: uuid.UUID | None = None,
    room_return_task_id: uuid.UUID | None = None,
) -> BuilderSession:
    """빌드 세션을 생성한다."""
    await resolve_private_actor(
        db, PrivateResourceActor(context.user_id, context.org_id, context.tenant_id)
    )
    session_id = (
        uuid.uuid5(
            uuid.NAMESPACE_URL,
            f"moldy:builder:{context.tenant_id}:{context.org_id}:{context.user_id}:{client_request_id}",
        )
        if client_request_id is not None
        else uuid.uuid4()
    )
    session = BuilderSession(
        id=session_id,
        user_id=context.user_id,
        org_id=context.org_id,
        tenant_id=context.tenant_id,
        user_request=user_request,
        room_return_task_id=room_return_task_id,
        status=BuilderStatus.BUILDING,
    )
    if client_request_id is None:
        db.add(session)
    else:
        try:
            async with db.begin_nested():
                db.add(session)
                await db.flush()
        except IntegrityError as exc:
            saved = await get_session(db, session_id, context)
            if saved is None:
                raise
            if (
                saved.user_request != user_request
                or saved.room_return_task_id != room_return_task_id
            ):
                raise ConflictError(
                    "BUILDER_REQUEST_CONFLICT", "같은 빌드 요청에 다른 메시지가 전달되었습니다."
                ) from exc
            return saved
    await db.commit()
    await db.refresh(session)
    return session


async def get_session(
    db: AsyncSession, session_id: uuid.UUID, context: OrgContext
) -> BuilderSession | None:
    await require_private_actor(db, context)
    result = await db.execute(
        select(BuilderSession).where(
            BuilderSession.id == session_id, private_builder_session(context)
        )
    )
    return result.scalar_one_or_none()


# ---------------------------------------------------------------------------
# 원자적 상태 전환 (재진입 방지)
# ---------------------------------------------------------------------------


async def claim_for_confirming(
    db: AsyncSession, session_id: uuid.UUID, context: OrgContext
) -> bool:
    """PREVIEW → CONFIRMING 원자적 전환. 성공하면 True.

    동시 confirm 요청이 오더라도 하나만 성공한다.
    """
    if await get_session(db, session_id, context) is None:
        return False
    try:
        await resolve_builder_actor(db, session_id, context.user_id)
    except AppError:
        return False
    claimed_id = await db.scalar(
        update(BuilderSession)
        .where(
            BuilderSession.id == session_id,
            private_builder_session(context),
            BuilderSession.status == BuilderStatus.PREVIEW,
        )
        .values(status=BuilderStatus.CONFIRMING)
        .returning(BuilderSession.id)
    )
    await db.commit()
    return claimed_id is not None


async def get_agent_by_id(
    db: AsyncSession, agent_id: uuid.UUID, context: OrgContext
) -> Agent | None:
    """Agent를 ID로 조회한다 (멱등 confirm 반환용)."""
    await require_private_actor(db, context)
    result = await db.execute(
        private_scoped(select(Agent).where(Agent.id == agent_id), Agent, context)
    )
    return result.scalar_one_or_none()


# ---------------------------------------------------------------------------
# 카탈로그 조회 (서브에이전트 동적 주입용, AD-7)
# ---------------------------------------------------------------------------


def _get_middlewares_catalog() -> list[dict[str, Any]]:
    """사용 가능한 미들웨어 카탈로그를 조회한다.

    deepagents가 자동 추가하는 빌트인 미들웨어는 제외하여
    중복 추가로 인한 오류를 방지한다.
    """
    # Superseded (``pii`` → guardrails) and disabled types are not recommended.
    return [
        entry
        for entry in get_middleware_registry(exclude_builtin=True)
        if is_offered(entry["type"])
    ]


# ---------------------------------------------------------------------------
# 모델 조회 (v3 노드 동적 주입용)
# ---------------------------------------------------------------------------


async def _get_default_model_name(db: AsyncSession) -> str:
    """에이전트에 할당할 기본 모델의 provider:model_name을 조회한다.

    우선순위:
    1. 환경변수 DEFAULT_AGENT_MODEL (설정된 경우)
    2. DB에서 is_default=True인 모델
    3. DB의 첫 번째 모델
    4. 빈 문자열 (phase6에서 fallback 처리)
    """
    from app.config import settings
    from app.models.model import Model

    # 1. 환경변수
    if settings.default_agent_model:
        return settings.default_agent_model

    # 2. DB default — Model 테이블에는 is_default unique 제약이 없으므로
    #    is_default=true row 가 여러 개여도 raise 하지 않도록 결정적 first 행 선택
    result = await db.execute(
        select(Model)
        .where(  # platform chat models only (E-07, memory plan Q14)
            Model.is_default.is_(True), Model.tenant_id.is_(None), Model.kind == "chat"
        )
        .order_by(Model.created_at.asc())
        .limit(1)
    )
    model = result.scalars().first()
    if model:
        return f"{model.provider}:{model.model_name}"

    # 3. 아무 모델 — 마찬가지로 결정적 순서 보장
    result = await db.execute(
        select(Model)
        .where(Model.tenant_id.is_(None), Model.kind == "chat")
        .order_by(Model.created_at.asc())
        .limit(1)
    )
    model = result.scalars().first()
    if model:
        return f"{model.provider}:{model.model_name}"

    return ""
