"""FastAPI dependencies — DB session, current user (JWT), CSRF guard.

ADR-016 §6.1. ``get_current_user`` retains its signature (returns a
``CurrentUser``) so existing routers keep compiling, but the body is
swapped from a hard-coded mock user to JWT cookie/Authorization-header
extraction. Tests inject auth via the cookies emitted by
``/api/auth/login`` (or directly call ``app.auth.jwt.create_access_token``).
"""

from __future__ import annotations

import logging
import secrets
import uuid
from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager, nullcontext
from dataclasses import dataclass
from typing import Annotated

from fastapi import Depends, HTTPException, Request
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.auth.cookies import ACTIVE_ORG_COOKIE
from app.auth.jwt import InvalidTokenError, access_expiry_for_subject, decode_token
from app.authz.org_context import OrgContext, resolve_org_context
from app.config import settings
from app.database import (
    bind_identity,
    bind_platform,
    bind_tenant,
    close_session_shielded,
    identity_scope,
    tenant_session,
)
from app.exceptions import AppError
from app.models.conversation import Conversation
from app.models.login_session import LoginSession
from app.services import user_service
from app.tenancy.context import TenantContext, tenant_context_from_org
from app.tenancy.deployment import require_platform_tenant_management
from app.tenancy.session_binding import bind_company_once, is_unbound

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class CurrentUser:
    """Lightweight projection of ``User`` carried through the request.

    Frozen + minimal: routers must not mutate the User row through this
    proxy. Workspace expansion (ADR-016 §7) will add an optional
    ``workspace_id`` here without breaking call sites.
    """

    id: uuid.UUID
    email: str
    name: str
    display_name: str | None = None
    avatar_mode: str = "auto"
    avatar_initials: str | None = None
    avatar_color: str = "mint"
    avatar_image_url: str | None = None
    is_super_user: bool = False
    session_version: int = 0
    login_session_id: uuid.UUID | None = None


async def get_db() -> AsyncGenerator[AsyncSession, None]:
    session = tenant_session(None)
    try:
        yield session
    finally:
        await close_session_shielded(session)


async def get_identity_db(db: AsyncSession = Depends(get_db)) -> AsyncSession:
    """The request session bound to the identity gateway scope (I-06).

    Only the account gateway routes (login, register, refresh, logout, profile,
    SSO sign-in) use it; they act before, or without, any company context.
    """
    await bind_identity(db)
    return db


def _extract_access_token(request: Request) -> str | None:
    """Pull the access token from the cookie first, Bearer header second.

    Cookie wins so the SPA's HttpOnly flow is the canonical path. Bearer
    fallback exists for tooling (curl, integration tests) — the server
    never differentiates between sources.
    """

    cookie = request.cookies.get(settings.cookie_name_access)
    if cookie:
        return cookie
    auth = request.headers.get("authorization") or request.headers.get("Authorization")
    if auth and auth.lower().startswith("bearer "):
        return auth[7:].strip() or None
    return None


async def _resolve_user(
    token: str, db: AsyncSession, *, expected_actor: uuid.UUID | None = None
) -> CurrentUser | None:
    try:
        payload = decode_token(token, expected_type="access")
    except InvalidTokenError:
        return None
    try:
        user_id = uuid.UUID(payload.sub)
    except (TypeError, ValueError):
        return None
    if expected_actor is not None and expected_actor != user_id:
        # A pinned read cannot inspect another actor's session under RLS.
        from app.error_codes import conversation_not_found

        raise conversation_not_found()
    with db.no_autoflush:
        async with identity_scope(db, user_id):
            user = await user_service.get_by_id(db, user_id)
            if (
                payload.sid is not None
                and await db.scalar(
                    select(LoginSession.id).where(
                        LoginSession.id == payload.sid,
                        LoginSession.user_id == user_id,
                        LoginSession.revoked_at.is_(None),
                        LoginSession.expires_at > func.now(),
                    )
                )
                is None
            ):
                return None
    if user is None or not user.is_active or user.session_version != payload.session_version:
        return None
    return CurrentUser(
        id=user.id,
        email=user.email,
        name=user.name,
        display_name=user.display_name,
        avatar_mode=user.avatar_mode,
        avatar_initials=user.avatar_initials,
        avatar_color=user.avatar_color,
        avatar_image_url=user.avatar_image_url,
        is_super_user=user.is_super_user,
        session_version=user.session_version,
        login_session_id=payload.sid,
    )


async def stream_session_is_current(request: Request, actor: CurrentUser) -> bool:
    token = _extract_access_token(request)
    if token is None:
        return False
    session_provider = request.app.dependency_overrides.get(get_db, get_db)
    async with asynccontextmanager(session_provider)() as db:
        current = await _resolve_user(token, db)
    return (
        current is not None
        and current.id == actor.id
        and current.session_version == actor.session_version
        and current.login_session_id == actor.login_session_id
    )


async def get_current_user(
    request: Request,
    db: AsyncSession = Depends(get_db),
) -> CurrentUser:
    """Require a valid access token. Raises 401 ``not_authenticated``."""

    return await authenticated_actor(request, db)


async def authenticated_actor(
    request: Request, db: AsyncSession, *, expected_actor: uuid.UUID | None = None
) -> CurrentUser:
    token = _extract_access_token(request)
    if not token:
        raise AppError(code="not_authenticated", message="인증이 필요합니다", status=401)
    user = await _resolve_user(token, db, expected_actor=expected_actor)
    if user is None:
        raise AppError(code="not_authenticated", message="인증이 필요합니다", status=401)
    request.state.current_user = user
    return user


def access_expires_at(request: Request, user_id: uuid.UUID) -> int:
    """Bind a long-lived read to the expiration of its original authenticated credential."""
    token = _extract_access_token(request)
    if token:
        try:
            return access_expiry_for_subject(token, user_id)
        except InvalidTokenError:
            pass
    raise AppError(code="not_authenticated", message="인증이 필요합니다", status=401)


async def get_current_user_optional(
    request: Request,
    db: AsyncSession = Depends(get_db),
) -> CurrentUser | None:
    """Anonymous-friendly variant. Returns ``None`` instead of 401."""

    token = _extract_access_token(request)
    if not token:
        return None
    user = await _resolve_user(token, db)
    if user is not None:
        request.state.current_user = user
    return user


async def require_super_user(
    user: CurrentUser = Depends(get_current_user),
) -> CurrentUser:
    """Gate operator-only endpoints (system credentials, model catalog…)."""

    if not user.is_super_user:
        raise AppError(code="forbidden", message="권한이 없습니다", status=403)
    return user


async def get_org_context(
    request: Request,
    user: CurrentUser = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> OrgContext:
    async with identity_scope(db, user.id):
        context = await resolve_org_context(
            db,
            user,
            cookie=request.cookies.get(ACTIVE_ORG_COOKIE),
        )
    await bind_tenant(db, context)
    request.state.org_context = context
    return context


async def get_company_db(
    request: Request,
    user: CurrentUser = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> AsyncSession:
    """I-06: a route without an org context runs in the caller's active company.

    Same resolution as ``get_org_context`` but never fails: a caller without an
    active organization keeps an unbound session (0 rows under RLS).
    """
    if is_unbound(db):
        try:
            async with identity_scope(db, user.id):
                context = await resolve_org_context(
                    db, user, cookie=request.cookies.get(ACTIVE_ORG_COOKIE)
                )
        except (AppError, HTTPException):
            return db
        await bind_company_once(db, context.tenant_id, user.id)
    return db


async def require_platform_operator(
    user: CurrentUser = Depends(require_super_user),
    db: AsyncSession = Depends(get_db),
) -> CurrentUser:
    """Operator screens for platform catalog rows (``tenant_id IS NULL``) run in platform scope."""
    await bind_platform(db, "operator.system_catalog")
    return user


async def get_tenant_context(
    request: Request,
    context: OrgContext = Depends(get_org_context),
    db: AsyncSession = Depends(get_db),
) -> TenantContext:
    tenant = await tenant_context_from_org(db, context)
    request.state.tenant_context = tenant
    return tenant


async def require_saas_platform_operator(
    user: CurrentUser = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> CurrentUser:
    """SaaS operator company screens read and change every company (platform scope, I-06)."""
    require_platform_tenant_management(user, settings.deployment_mode)
    await bind_platform(db, "platform.tenant_admin")
    return user


async def owned_conversation(
    conversation_id: uuid.UUID,
    db: AsyncSession = Depends(get_db),
    context: OrgContext = Depends(get_org_context),
) -> Conversation:
    """Resolve a path ``conversation_id`` to the caller's own conversation.

    Collapses the ``get_owned_conversation`` + ``if is None: raise`` block
    duplicated across ~13 conversation routers (BE-D1). Returning 404 for a
    foreign owner (never 403) keeps the enumeration-oracle contract in one
    place (rules/security.md). Use as ``conv: Conversation =
    Depends(owned_conversation)`` when the handler needs the row, or
    ``dependencies=[Depends(owned_conversation)]`` for a pure ownership gate.
    """

    from app.authz.conversation_scope import load_private_conversation
    from app.error_codes import conversation_not_found

    conv = await load_private_conversation(db, conversation_id, context)
    if conv is None:
        raise conversation_not_found()
    return conv


OwnedConversation = Annotated[Conversation, Depends(owned_conversation)]


async def _chat_submission_conversation(
    request: Request, conversation: OwnedConversation
) -> AsyncGenerator[Conversation, None]:
    """Keep the bounded scheduling priority through the private HTTP stream."""
    transport = getattr(request.app.state, "room_timeline", None)
    with nullcontext() if transport is None else transport.hub.capacity.private_submission():
        yield conversation


ChatSubmissionConversation = Annotated[
    Conversation, Depends(_chat_submission_conversation, scope="request")
]


_CSRF_SAFE_METHODS = frozenset({"GET", "HEAD", "OPTIONS"})


async def verify_csrf(
    request: Request,
    user: CurrentUser = Depends(get_current_user),
) -> None:
    """Double-submit CSRF check (header == cookie, both signed for ``user``).

    ``GET``/``HEAD``/``OPTIONS`` are exempt (no state change). For
    mutations we require ``X-CSRF-Token`` to match the ``moldy_csrf``
    cookie *and* its JWT ``sub`` to equal the current user — so a
    forwarded cookie from a different account is rejected.
    """

    if request.method in _CSRF_SAFE_METHODS:
        return
    header = request.headers.get("x-csrf-token") or request.headers.get("X-CSRF-Token")
    cookie = request.cookies.get(settings.cookie_name_csrf)
    if not header or not cookie or not secrets.compare_digest(header, cookie):
        raise AppError(code="csrf_mismatch", message="CSRF 검증 실패", status=403)
    try:
        payload = decode_token(header, expected_type="csrf")
    except InvalidTokenError as exc:
        raise AppError(code="csrf_mismatch", message="CSRF 검증 실패", status=403) from exc
    if (
        payload.sub != str(user.id)
        or payload.session_version != user.session_version
        or payload.sid != user.login_session_id
    ):
        raise AppError(code="csrf_mismatch", message="CSRF 검증 실패", status=403)
