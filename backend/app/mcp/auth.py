"""Credential resolution for MCP connections.

An expired OAuth token is refreshed in its own transaction (1-3): the request session
only reads the credential, a separate tenant session locks the row, re-checks expiry,
calls the provider and commits. A rotated refresh token or an ``auth_needed`` verdict
therefore survives a later rollback of the request, and two requests refreshing the
same credential use the refresh token once. Provider/network trouble is ``transient``
and never changes the credential's status.
"""

from __future__ import annotations

import asyncio
import functools
import logging
import uuid
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from typing import Any, Literal

import anyio
from sqlalchemy import select, text
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession

from app.credentials import service as credential_service
from app.credentials import tenant_encryption
from app.credentials.boundary import open_values
from app.credentials.interpolation import resolve_deep
from app.credentials.oauth2_base import (
    classify_refresh_failure,
    is_token_expired,
    refresh_oauth_token,
)
from app.credentials.registry import registry
from app.database import SessionTenant, async_session, is_postgres, platform_session, tenant_session
from app.models.credential import Credential

logger = logging.getLogger(__name__)

TRANSIENT_ERROR = "일시적으로 연결할 수 없음"
_LOCK_TIMEOUT = "5s"
_BACKGROUND_LOCK_TIMEOUT = "60s"

_pending_company_keys: ContextVar[set[uuid.UUID] | None] = ContextVar(
    "mcp_pending_company_keys", default=None
)


@dataclass(frozen=True)
class ResolvedMcpAuth:
    credentials: dict[str, Any] | None
    headers: dict[str, str]
    error: str | None = None
    status: str | None = None
    tenant_key_pending: bool = False


@dataclass(frozen=True)
class _Refresh:
    outcome: Literal["refreshed", "fresh", "rejected", "transient", "missing"]
    error: str | None = None
    tenant_key_pending: bool = False


def _definition_headers(definition_key: str, credentials: dict[str, Any]) -> dict[str, str]:
    definition = registry.get(definition_key)
    if definition is None or definition.authenticate is None:
        return {}
    raw_headers = definition.authenticate.properties.get("headers", {})
    if not isinstance(raw_headers, dict):
        return {}
    resolved = resolve_deep(raw_headers, credentials)
    return {str(k): str(v) for k, v in resolved.items() if v is not None}


def _resolve_static_headers(
    static_headers: dict[str, Any] | None,
    credentials: dict[str, Any],
) -> dict[str, str]:
    if not static_headers:
        return {}
    resolved = resolve_deep(dict(static_headers), credentials)
    return {str(k): str(v) for k, v in resolved.items() if v is not None}


def _needs_refresh(credential: Credential, data: dict[str, Any]) -> bool:
    definition = registry.get(credential.definition_key)
    return (
        definition is not None
        and definition.pre_authentication is not None
        and credential.definition_key.endswith("oauth2")
        and is_token_expired(data)
    )


def _refresh_session(credential: Credential) -> AsyncSession:
    if credential.tenant_id is None:
        return platform_session("mcp.credential_refresh", maker=async_session)
    return tenant_session(
        SessionTenant(credential.tenant_id, credential.user_id), maker=async_session
    )


async def _audit(db: AsyncSession, credential: Credential, error: str | None = None) -> None:
    await credential_service.write_audit_log(
        db,
        credential_id=credential.id,
        actor_user_id=credential.user_id,
        action="refresh",
        source="runtime",
        error=error,
        metadata={"reason": "mcp_auth_resolver"},
    )


async def _refresh_in_own_session(credential: Credential) -> _Refresh:
    """Lock, re-check, refresh and commit outside the request transaction."""

    credential_id = credential.id  # rows of a failed session are expired: never read them
    async with _refresh_session(credential) as db:
        try:
            if is_postgres(db):
                await db.execute(text(f"SET LOCAL lock_timeout = '{_LOCK_TIMEOUT}'"))
            # NO KEY UPDATE: only non-key columns change, so foreign-key inserts that hold
            # KEY SHARE on the row (the request's own included) do not block the refresh.
            row = await db.scalar(
                select(Credential)
                .where(Credential.id == credential_id)
                .with_for_update(key_share=True)
                .execution_options(populate_existing=True)
            )
        except SQLAlchemyError as exc:  # lock timeout, pool timeout, lost connection
            logger.warning(
                "mcp credential refresh could not lock credential_id=%s: %s",
                credential_id,
                type(exc).__name__,
            )
            await db.rollback()
            return _Refresh("transient")
        if row is None:
            await db.rollback()
            return _Refresh("missing")
        if row.status == "auth_needed" and credential.status != "auth_needed":
            # Another request's refresh was just refused: do not spend the token again.
            await db.rollback()
            return _Refresh("rejected", error="token refresh was refused")
        data = await open_values(row, "refresh")
        if not _needs_refresh(row, data):
            await db.rollback()
            return _Refresh("fresh")
        if await tenant_encryption.seal_needs_company_lock(row, db):
            tenant_id = row.tenant_id
            await db.rollback()
            if tenant_id is not None:
                _company_key_needed(tenant_id)
            return _Refresh("transient", tenant_key_pending=True)
        definition = registry.require(row.definition_key)
        # From the provider call to the commit a cancellation would lose a rotated token.
        result = _Refresh("transient")
        with anyio.CancelScope(shield=True):
            result = await _call_provider_and_commit(db, row, definition, data, credential_id)
    return result


async def _call_provider_and_commit(
    db: AsyncSession,
    row: Credential,
    definition: Any,
    data: dict[str, Any],
    credential_id: uuid.UUID,
) -> _Refresh:
    try:
        data = await refresh_oauth_token(definition, data)
    except Exception as exc:
        if classify_refresh_failure(exc) == "transient":
            logger.warning(
                "mcp credential refresh temporarily failed credential_id=%s: %s",
                credential_id,
                type(exc).__name__,
            )
            await db.rollback()
            return _Refresh("transient")
        error = str(exc)
        try:
            row.status = "auth_needed"
            await _audit(db, row, error)
            await db.commit()
        except Exception as failure:
            logger.warning(
                "metric=mcp_refresh_commit_failed credential_id=%s: %s",
                credential_id,
                type(failure).__name__,
            )
            await db.rollback()
        return _Refresh("rejected", error=error)
    try:
        await tenant_encryption.seal(row, data, db=db)
        row.status = "active"
        await _audit(db, row)
        await db.commit()
    except Exception as failure:
        logger.warning(
            "metric=mcp_refresh_commit_failed credential_id=%s: %s",
            credential_id,
            type(failure).__name__,
        )
        await db.rollback()
        return _Refresh("transient")
    return _Refresh("refreshed")


_preparing: set[uuid.UUID] = set()
_background: set[asyncio.Task[None]] = set()


def _company_key_needed(tenant_id: uuid.UUID) -> None:
    """Hand the company key to the collector, else prepare it in the background.

    Without a collector the caller's transaction may still hold the company row, so the
    key is made by a task that waits for that row instead of inside the caller."""

    pending = _pending_company_keys.get()
    if pending is not None:
        pending.add(tenant_id)
        return
    if tenant_id in _preparing:
        return
    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        return
    _preparing.add(tenant_id)
    task = loop.create_task(_prepare_company_key(tenant_id, _BACKGROUND_LOCK_TIMEOUT))
    _background.add(task)

    def done(finished: asyncio.Task[None]) -> None:
        _background.discard(finished)
        _preparing.discard(tenant_id)

    task.add_done_callback(done)


async def _prepare_company_key(tenant_id: uuid.UUID, lock_timeout: str) -> None:
    try:
        async with tenant_session(SessionTenant(tenant_id), maker=async_session) as db:
            if is_postgres(db):
                await db.execute(text(f"SET LOCAL lock_timeout = '{lock_timeout}'"))
            await tenant_encryption.prepare_company_key(db, tenant_id)
            await db.commit()
    except Exception as exc:
        logger.warning(
            "company key preparation failed tenant_id=%s: %s", tenant_id, type(exc).__name__
        )


@asynccontextmanager
async def company_keys_after_transaction() -> AsyncIterator[None]:
    """Prepare company keys a refresh had to skip, once the wrapped transaction ended.

    Wrap the whole request transaction (commit or rollback included): a refresh that
    found no usable company key returns ``transient`` without calling the provider,
    and the key is created here, when no transaction holds the company row. Callers
    without this wrapper get the key from a background task (``_company_key_needed``).
    """

    pending: set[uuid.UUID] = set()
    token = _pending_company_keys.set(pending)
    try:
        yield
    finally:
        _pending_company_keys.reset(token)
        for tenant_id in pending:
            await _prepare_company_key(tenant_id, _LOCK_TIMEOUT)


def after_company_keys[**P, R](
    fn: Callable[P, Awaitable[R]],
) -> Callable[P, Awaitable[R]]:
    """Run ``fn`` (a whole request transaction) inside :func:`company_keys_after_transaction`."""

    @functools.wraps(fn)
    async def wrapper(*args: P.args, **kwargs: P.kwargs) -> R:
        async with company_keys_after_transaction():
            return await fn(*args, **kwargs)

    wrapper.after_company_keys = True  # type: ignore[attr-defined]
    return wrapper


async def resolve_mcp_auth(
    db: AsyncSession,
    *,
    credential_id: uuid.UUID | None,
    user_id: uuid.UUID | None,
    static_headers: dict[str, Any] | None = None,
) -> ResolvedMcpAuth:
    if credential_id is None:
        return ResolvedMcpAuth(
            credentials=None,
            headers=_resolve_static_headers(static_headers, {}),
        )

    stmt = select(Credential).where(Credential.id == credential_id)
    if user_id is not None:
        stmt = stmt.where(Credential.user_id == user_id)
    credential = (await db.execute(stmt)).scalar_one_or_none()
    if credential is None:
        return ResolvedMcpAuth(
            credentials=None,
            headers={},
            error="credential not found",
            status="credential_not_found",
        )

    data = await open_values(credential, "refresh")
    if _needs_refresh(credential, data):
        refresh = await _refresh_in_own_session(credential)
        if refresh.outcome == "missing":
            return ResolvedMcpAuth(
                credentials=None,
                headers={},
                error="credential not found",
                status="credential_not_found",
            )
        if refresh.outcome == "transient":
            return ResolvedMcpAuth(
                credentials=None,
                headers={},
                error=TRANSIENT_ERROR,
                status="transient",
                tenant_key_pending=refresh.tenant_key_pending,
            )
        await db.execute(
            select(Credential)
            .where(Credential.id == credential.id)
            .execution_options(populate_existing=True)
        )
        if refresh.outcome == "rejected":
            return ResolvedMcpAuth(
                credentials=None,
                headers={},
                error=refresh.error,
                status="auth_needed",
            )
        data = await open_values(credential, "refresh")

    headers = _resolve_static_headers(static_headers, data)
    headers.update(_definition_headers(credential.definition_key, data))
    return ResolvedMcpAuth(credentials=data, headers=headers)


__all__ = [
    "ResolvedMcpAuth",
    "after_company_keys",
    "company_keys_after_transaction",
    "resolve_mcp_auth",
]
