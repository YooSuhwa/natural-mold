"""Auth flows: register, authenticate, issue tokens, rotate refresh, revoke.

Stateless on purpose — every helper takes the DB session as the first
argument so the router can drive transaction boundaries. Refresh
rotation + replay detection are concentrated here so the policy lives in
one place.
"""

from __future__ import annotations

import asyncio
import hashlib
import hmac
import logging
import uuid
from datetime import UTC, datetime, timedelta

from fastapi import Request
from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.auth.jwt import (
    InvalidTokenError,
    create_access_token,
    create_csrf_token,
    create_refresh_token,
    decode_token,
    hash_refresh_token,
    issue_session_ids,
)
from app.auth.password import hash_password, verify_password
from app.auth.sso.session_gate import refresh_session_gate
from app.authz.login_scope import login_owned_by, refresh_owned_by
from app.config import settings
from app.database import is_postgres
from app.exceptions import AppError
from app.models.login_session import LoginSession
from app.models.refresh_token import RefreshToken
from app.models.user import User
from app.schemas.auth import RegisterRequest
from app.services import registration_service, user_service

logger = logging.getLogger(__name__)

_DUMMY_PASSWORD_HASH = hash_password("__timing_pad__")


def client_ip(request: Request) -> str | None:
    """Best-effort IP extraction (X-Forwarded-For first, then peer)."""

    xff = request.headers.get("x-forwarded-for")
    if xff:
        return xff.split(",")[0].strip() or None
    return request.client.host if request.client else None


def user_agent(request: Request) -> str | None:
    return request.headers.get("user-agent")


async def register(
    db: AsyncSession, payload: RegisterRequest, request: Request
) -> registration_service.Registration:
    """Apply registration policy and atomically prepare account/scope membership."""
    return await registration_service.register(db, payload, request)


async def authenticate(db: AsyncSession, *, email: str, password: str) -> User:
    """Verify credentials and bump login bookkeeping.

    Raises ``AppError`` with the appropriate status:
    * 401 ``invalid_credentials`` — wrong email/password (uniform message
      to avoid an enumeration oracle).
    * 423 ``account_locked`` — too many recent failures.
    * 403 ``account_inactive`` — admin-disabled account.
    """

    user = await user_service.get_by_email(db, email, lock_for_update=True)
    if user is None:
        await asyncio.to_thread(verify_password, password, _DUMMY_PASSWORD_HASH)
        raise AppError(
            code="invalid_credentials",
            message="이메일 또는 비밀번호가 올바르지 않습니다",
            status=401,
        )
    if not user.is_active:
        raise AppError(
            code="account_inactive",
            message="비활성화된 계정입니다",
            status=403,
        )
    if user_service.is_locked(user):
        raise AppError(
            code="account_locked",
            message="로그인 시도가 많아 계정이 잠겼습니다. 잠시 후 다시 시도하세요",
            status=423,
        )
    if not await asyncio.to_thread(verify_password, password, user.hashed_password):
        await user_service.record_login_failure(db, user)
        await db.commit()
        raise AppError(
            code="invalid_credentials",
            message="이메일 또는 비밀번호가 올바르지 않습니다",
            status=401,
        )
    return user


async def issue_tokens(
    db: AsyncSession,
    user: User,
    request: Request,
    auth_method: str | None = None,
    *,
    sso_connection_id: uuid.UUID | None = None,
    oidc_config_hash: str | None = None,
) -> tuple[str, str, str]:
    """Mint access/refresh/csrf and persist the refresh hash.

    Returns ``(access, refresh, csrf)`` for the cookie helper. ``auth_method`` (H-08)
    rides on the refresh row and every rotation of it.
    """

    access, _refresh_row, refresh, csrf = await _issue_tokens_with_row(
        db,
        user,
        request,
        auth_method,
        sso_connection_id=sso_connection_id,
        oidc_config_hash=oidc_config_hash,
    )
    return access, refresh, csrf


async def _issue_tokens_with_row(
    db: AsyncSession,
    user: User,
    request: Request,
    auth_method: str | None = None,
    *,
    login: LoginSession | None = None,
    sso_connection_id: uuid.UUID | None = None,
    oidc_config_hash: str | None = None,
) -> tuple[str, RefreshToken, str, str]:
    """Like :func:`issue_tokens` but also returns the new ``RefreshToken``.

    Internal helper for the rotation flow, which needs the row id to
    wire ``old.replaced_by_id`` for the race-vs-replay disambiguation.
    """

    expires_at = datetime.now(UTC) + timedelta(days=settings.refresh_token_expire_days)
    if login is None and issue_session_ids():
        login = LoginSession(
            user_id=user.id,
            expires_at=expires_at,
            auth_method=auth_method,
            sso_connection_id=sso_connection_id,
            oidc_config_hash=oidc_config_hash,
        )
        db.add(login)
        await db.flush()
    if login is not None:
        login.expires_at = expires_at
    sid = login.id if login is not None else None
    access = create_access_token(
        user.id, is_super_user=user.is_super_user, session_version=user.session_version, sid=sid
    )
    refresh, _jti, refresh_hash = create_refresh_token(
        user.id, session_version=user.session_version, sid=sid
    )
    csrf = create_csrf_token(user.id, session_version=user.session_version, sid=sid)

    row = RefreshToken(
        login_session_id=sid,
        user_id=user.id,
        token_hash=refresh_hash,
        expires_at=expires_at,
        user_agent=user_agent(request),
        ip=client_ip(request),
        auth_method=auth_method,
    )
    db.add(row)
    await db.flush()
    return access, row, refresh, csrf


async def _revoke_all_active(db: AsyncSession, user_id: uuid.UUID) -> None:
    """Force-logout: revoke every active refresh row for the user."""

    await db.execute(
        update(RefreshToken)
        .where(refresh_owned_by(user_id), RefreshToken.revoked_at.is_(None))
        .values(revoked_at=datetime.now(UTC))
    )


async def revoke_all_refresh_tokens(db: AsyncSession, user_id: uuid.UUID) -> None:
    """Public force-logout seam for company membership lifecycle (plan 8.1)."""

    await _revoke_all_active(db, user_id)


def _aware(dt: datetime) -> datetime:
    """Coerce a naive datetime (SQLite test rows) to UTC-aware."""

    return dt if dt.tzinfo is not None else dt.replace(tzinfo=UTC)


def _invalid_refresh() -> AppError:
    return AppError(code="invalid_refresh", message="세션이 만료되었습니다", status=401)


async def _find_race_chain_head(
    db: AsyncSession, row: RefreshToken, request: Request, now: datetime
) -> RefreshToken | None:
    """Follow one eligible link in a concurrent refresh chain.

    Returns the next replacement when ALL of the following hold; the
    caller chain-rotates from it instead of triggering mass-revoke:

    1. ``row.replaced_by_id`` is set (row was *rotated*, not logged out
       or mass-revoked).
    2. The revocation is within ``settings.refresh_rotation_grace_seconds``.
    3. The originating user-agent matches the current request — a cheap
       binding that blocks a stolen-cookie attacker on a different
       browser. Not cryptographic, but materially raises the bar over
       "any presenter of the stale token wins".
    4. The replacement is unexpired and either active or itself rotated.
       The caller locks each link and repeats these checks until an active row.

    A legacy predecessor of a signed-out login fails only that login.
    Any other revoked-row presentation returns ``None`` ⇒ caller treats
    it as a replay attack and burns the user's whitelist.
    """

    if row.replaced_by_id is None or row.revoked_at is None:
        return None
    grace = timedelta(seconds=settings.refresh_rotation_grace_seconds)
    if grace.total_seconds() <= 0:
        return None
    if now - _aware(row.revoked_at) > grace:
        return None
    if (row.user_agent or "") != (user_agent(request) or ""):
        return None
    replacement = (
        await db.execute(select(RefreshToken).where(RefreshToken.id == row.replaced_by_id))
    ).scalar_one_or_none()
    if (
        replacement is None
        or replacement.user_id != row.user_id
        or replacement.auth_method != row.auth_method
        or (
            row.login_session_id is not None
            and replacement.login_session_id != row.login_session_id
        )
    ):
        return None
    if replacement.revoked_at is not None and replacement.replaced_by_id is None:
        if row.login_session_id is None and replacement.login_session_id is not None:
            await _locked_session(db, row.user_id, replacement.login_session_id)
        return None
    if _aware(replacement.expires_at) <= now:
        return None
    return replacement


async def _locked_user(db: AsyncSession, user_id: uuid.UUID) -> User:
    user = await db.scalar(_lock_select(select(User).where(User.id == user_id), db))
    if user is None or not user.is_active:
        raise _invalid_refresh()
    return user


async def _locked_session(db: AsyncSession, user_id: uuid.UUID, sid: uuid.UUID) -> LoginSession:
    row = await db.scalar(
        _lock_select(
            select(LoginSession).where(LoginSession.id == sid, login_owned_by(user_id)), db
        )
    )
    if row is None or row.revoked_at is not None or _aware(row.expires_at) <= datetime.now(UTC):
        raise _invalid_refresh()
    return row


async def _perform_rotation(
    db: AsyncSession,
    old_row: RefreshToken,
    user: User,
    request: Request,
    now: datetime,
    login: LoginSession | None = None,
) -> tuple[str, str, str]:
    """Mint a new token leg, revoke ``old_row``, link the chain.

    Caller is responsible for ensuring ``old_row`` is the locked +
    re-verified-active result of ``_lock_active_row`` — otherwise a
    concurrent rotation from the same row could orphan a leg
    (see :func:`rotate_refresh` chain-walk loop).
    """

    await refresh_session_gate(db, user, old_row.auth_method)
    access, new_row, new_refresh, csrf = await _issue_tokens_with_row(
        db, user, request, old_row.auth_method, login=login
    )
    old_row.login_session_id = new_row.login_session_id
    old_row.revoked_at = now
    old_row.replaced_by_id = new_row.id
    return access, new_refresh, csrf


def _lock_select(stmt, db: AsyncSession):
    """Apply ``SELECT ... FOR UPDATE`` on Postgres only.

    SQLite (test path) ignores row locks safely because the test runner
    never executes concurrent writers against the same session.
    """

    stmt = stmt.execution_options(populate_existing=True)
    return stmt.with_for_update() if is_postgres(db) else stmt


_MAX_CHAIN_FOLLOW = 5


async def rotate_refresh(
    db: AsyncSession, refresh_token: str, request: Request
) -> tuple[str, str, str, User]:
    """Validate + rotate a refresh token.

    Three outcomes for a candidate row at each chain step:

    * **Live** — normal path: revoke the locked row, mint replacement,
      link ``old.replaced_by_id``.
    * **Race** — row is revoked but its rotation chain is intact and
      the request looks like a tab-race (see :func:`_find_race_chain_head`).
      Follow the chain forward and retry. Bounded by ``_MAX_CHAIN_FOLLOW``.
    * **Replay** — row is revoked with no eligible race chain. Burn the
      user's entire refresh whitelist (force re-login) and 401.

    The chain-walk loop is what makes concurrent rotations from the same
    row safe: ``FOR UPDATE`` serialises writers on Postgres so the loser
    of a race observes the winner's revocation and follows the chain
    instead of producing an orphaned leg (HANDOFF #2b).

    The user row is exclusively locked *before* the token row. Company exit holds the
    user row FOR UPDATE before revoking (B-15), so both sides lock user -> token:
    a rotation racing a last-company removal either commits first (and its new
    leg is revoked by the exit) or waits and then observes the revocation.

    Returns ``(access, refresh, csrf, user)`` so the router can set
    cookies and respond with the latest user projection.
    """

    try:
        payload = decode_token(refresh_token, expected_type="refresh")
    except InvalidTokenError as exc:
        raise _invalid_refresh() from exc
    try:
        user_id = uuid.UUID(payload.sub)
    except ValueError as exc:
        raise _invalid_refresh() from exc
    user = await _locked_user(db, user_id)
    if user.session_version != payload.session_version:
        raise _invalid_refresh()

    digest = hash_refresh_token(refresh_token)
    locked = (
        await db.execute(
            _lock_select(select(RefreshToken).where(RefreshToken.token_hash == digest), db)
        )
    ).scalar_one_or_none()
    if (
        locked is None
        or locked.user_id != user_id
        or _aware(locked.expires_at) <= datetime.now(UTC)
    ):
        raise _invalid_refresh()
    if payload.sid is not None and locked.login_session_id != payload.sid:
        raise _invalid_refresh()
    origin = locked
    last_user_id = locked.user_id

    for _ in range(_MAX_CHAIN_FOLLOW):
        last_user_id = locked.user_id
        now = datetime.now(UTC)

        if locked.user_id != user_id or (payload.sid and locked.login_session_id != payload.sid):
            raise _invalid_refresh()
        login = None
        if locked.login_session_id is not None:
            login = await _locked_session(db, user_id, locked.login_session_id)
            if login.auth_method != locked.auth_method:
                raise _invalid_refresh()
        if locked.revoked_at is None:
            if _aware(locked.expires_at) <= now:
                raise _invalid_refresh()
            access, new_refresh, csrf = await _perform_rotation(
                db, locked, user, request, now, login
            )
            origin.login_session_id = locked.login_session_id
            return access, new_refresh, csrf, user

        chain_head = await _find_race_chain_head(db, locked, request, now)
        if chain_head is None:
            logger.warning(
                "Refresh-token replay detected for user_id=%s; revoking all active tokens.",
                locked.user_id,
            )
            await _revoke_all_active(db, locked.user_id)
            await db.commit()
            raise _invalid_refresh()

        logger.info(
            "Refresh-token race resolved for user_id=%s; chaining from replacement.",
            locked.user_id,
        )
        relocked = (
            await db.execute(
                _lock_select(select(RefreshToken).where(RefreshToken.id == chain_head.id), db)
            )
        ).scalar_one_or_none()
        if relocked is None:
            raise _invalid_refresh()
        locked = relocked

    logger.warning(
        "Refresh-token chain follow exhausted for user_id=%s after %d hops",
        last_user_id,
        _MAX_CHAIN_FOLLOW,
    )
    raise _invalid_refresh()


def logout_context(sid: uuid.UUID) -> str:
    return hashlib.sha256(f"logout-v1/{sid}".encode()).hexdigest()


async def end_login(
    db: AsyncSession,
    user_id: uuid.UUID,
    version: int,
    sid: uuid.UUID | None,
    refresh: str | None,
    context: str | None,
) -> None:
    if context is not None and (
        sid is None or not hmac.compare_digest(context.encode(), logout_context(sid).encode())
    ):
        raise AppError("logout_context_mismatch", "로그인 정보가 변경되었습니다.", 403)
    user = await _locked_user(db, user_id)
    if user.session_version != version:
        raise _invalid_refresh()
    if sid is None:
        if not refresh:
            return
        try:
            claims = decode_token(refresh, expected_type="refresh")
        except InvalidTokenError:
            return
        if (
            claims.sub != str(user_id)
            or claims.session_version != version
            or claims.sid is not None
        ):
            return
        token = await db.scalar(
            _lock_select(
                select(RefreshToken).where(
                    RefreshToken.token_hash == hash_refresh_token(refresh),
                    refresh_owned_by(user_id),
                ),
                db,
            )
        )
        if token is None or _aware(token.expires_at) <= datetime.now(UTC):
            return
        predecessors: list[RefreshToken] = []
        while token.login_session_id is None and token.revoked_at is not None:
            if token.replaced_by_id is None:
                return
            if len(predecessors) >= _MAX_CHAIN_FOLLOW:
                raise _invalid_refresh()
            successor = await db.scalar(
                _lock_select(
                    select(RefreshToken).where(
                        RefreshToken.id == token.replaced_by_id,
                        refresh_owned_by(user_id),
                    ),
                    db,
                )
            )
            if (
                successor is None
                or successor.auth_method != token.auth_method
                or _aware(successor.expires_at) <= datetime.now(UTC)
            ):
                raise _invalid_refresh()
            predecessors.append(token)
            token = successor
        if token.login_session_id is None:
            login = LoginSession(
                user_id=user_id, auth_method=token.auth_method, expires_at=token.expires_at
            )
            db.add(login)
            await db.flush()
            token.login_session_id = login.id
            token.revoked_at = datetime.now(UTC)
        else:
            login = await _locked_session(db, user_id, token.login_session_id)
            if login.auth_method != token.auth_method:
                raise _invalid_refresh()
        for previous in predecessors:
            previous.login_session_id = login.id
    else:
        login = await _locked_session(db, user_id, sid)
    login.revoked_at = datetime.now(UTC)
    login.revoke_reason = "logout"
    await db.execute(
        update(RefreshToken)
        .where(
            refresh_owned_by(user_id),
            RefreshToken.login_session_id == login.id,
            RefreshToken.revoked_at.is_(None),
        )
        .values(revoked_at=login.revoked_at)
    )
