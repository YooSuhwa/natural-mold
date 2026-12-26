"""Authorization and execution rules shared by every connection provider."""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Mapping
from typing import Any, cast
from uuid import UUID

from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.authz import audit_actions
from app.authz.connection_scope import lock_local_credential
from app.authz.credential_binding_scope import my_profiles
from app.authz.org_context import OrgContext
from app.authz.private_actor import require_private_actor
from app.authz.runtime import runtime_authz
from app.authz.service import AuthzService
from app.config import settings
from app.exceptions import (
    AppError,
    ConflictError,
    ExternalServiceError,
    ForbiddenError,
    NotFoundError,
    ValidationError,
)
from app.execution_digest import digest
from app.models.connection_profile import ConnectionProfile
from app.models.organization import Tenant
from app.services import audit_service

from .contracts import (
    ConnectionProvider,
    DelegatedAccount,
    HeaderAccount,
    Owner,
    Profile,
    ProviderTool,
    Status,
    ToolResult,
    UnknownExecution,
    Unsupported,
)
from .providers.moldy import LocalOwner
from .registry import get_provider, validated_tools

PROVIDER_TIMEOUT = 30


def require_profiles() -> None:
    if not settings.connection_profiles_enabled:
        raise NotFoundError("connection_profiles_disabled", "연결 프로필 기능이 꺼져 있습니다.")


def enabled_in(policy: Mapping[str, Any] | None, provider_key: str) -> bool:
    if provider_key == "moldy":
        return True
    selected = (policy or {}).get("connection_providers")
    return isinstance(selected, dict) and selected.get(provider_key) is True


async def provider_enabled(db: AsyncSession, tenant_id: UUID, provider_key: str) -> bool:
    if provider_key == "moldy":
        return True
    if not settings.connection_profiles_enabled:
        return False
    try:
        get_provider(provider_key)
    except NotFoundError:
        return False
    policy = await db.scalar(
        select(Tenant.settings).where(Tenant.id == tenant_id, Tenant.status == "active")
    )
    return enabled_in(policy, provider_key)


async def require_provider(db: AsyncSession, tenant_id: UUID, key: str) -> ConnectionProvider:
    require_profiles()
    provider = get_provider(key)
    if not await provider_enabled(db, tenant_id, key):
        raise ForbiddenError(
            "connection_provider_disabled", "회사에서 이 연결 서비스를 사용하지 않습니다."
        )
    return provider


async def owned_profile(
    db: AsyncSession, ctx: OrgContext, profile_id: UUID, *, lock: bool = False
) -> ConnectionProfile:
    require_profiles()
    await require_private_actor(db, ctx)
    query = (
        select(ConnectionProfile)
        .where(my_profiles(ctx), ConnectionProfile.id == profile_id)
        .execution_options(populate_existing=True)
    )
    if lock:
        await lock_local_credential(db, ctx, profile_id)
        query = query.with_for_update()
    profile = await db.scalar(query)
    if profile is None:
        raise NotFoundError("connection_not_found", "내 연결을 찾지 못했습니다.")
    return profile


def provider_profile(
    db: AsyncSession,
    ctx: OrgContext,
    row: ConnectionProfile,
    *,
    authz: AuthzService | None = None,
    origin: str | None = None,
) -> Profile:
    subject = digest(["connection_owner", str(ctx.tenant_id), str(ctx.user_id)])
    owner: Owner
    if row.provider_key == "moldy":
        owner = LocalOwner(subject, db, ctx, row, authz or runtime_authz(), origin)
    else:
        owner = Owner(subject)
    return Profile(owner, row.definition_key, cast(Status, row.status), row.external_account_ref)


async def checked[T](operation: Awaitable[T]) -> T:
    try:
        async with asyncio.timeout(PROVIDER_TIMEOUT):
            return await operation
    except (AppError, HTTPException, Unsupported):
        raise
    except Exception:
        raise ExternalServiceError(
            "connection_provider_unavailable",
            "연결 서비스가 응답하지 않습니다. 잠시 후 다시 시도해 주세요.",
        ) from None


async def record(
    db: AsyncSession,
    ctx: OrgContext,
    profile_id: UUID,
    action: str,
    metadata: dict[str, Any],
    *,
    outcome: str = "success",
) -> None:
    await audit_service.record_event(
        db,
        actor_type="user",
        actor_user_id=ctx.user_id,
        action=action,
        target_type="connection_profile",
        target_id=profile_id,
        outcome=outcome,
        metadata=metadata,
        tenant_id=ctx.tenant_id,
        org_id=ctx.org_id,
    )


async def _active(
    db: AsyncSession, ctx: OrgContext, profile_id: UUID, *, expected_revision: int | None = None
) -> tuple[ConnectionProvider, Profile]:
    row = await owned_profile(db, ctx, profile_id)
    provider = await require_provider(db, ctx.tenant_id, row.provider_key)
    if expected_revision is not None and row.credential_revision != expected_revision:
        raise ConflictError("connection_changed", "연결 계정이 변경됐습니다. 다시 확인해 주세요.")
    grant = row.credential_revision
    profile = provider_profile(db, ctx, row)
    if row.status != "active" or await checked(provider.status(profile)) != "active":
        raise ConflictError("connection_inactive", "연결 상태를 확인하고 다시 로그인해 주세요.")
    if provider.key != "moldy":
        current = await owned_profile(db, ctx, profile_id)
        if (
            current.status != "active"
            or current.credential_revision != grant
            or current.definition_key != profile.definition_key
            or current.external_account_ref != profile.external_account_ref
            or current.provider_key != provider.key
            or await require_provider(db, ctx.tenant_id, current.provider_key) is not provider
        ):
            raise ConflictError(
                "connection_changed", "연결 계정이 변경됐습니다. 다시 확인해 주세요."
            )
    return provider, profile


async def resolve_account(
    db: AsyncSession, ctx: OrgContext, profile_id: UUID, *, expected_revision: int | None = None
) -> HeaderAccount | DelegatedAccount:
    provider, profile = await _active(db, ctx, profile_id, expected_revision=expected_revision)
    return await checked(provider.resolve(profile))


async def list_provider_tools(
    db: AsyncSession, ctx: OrgContext, profile_id: UUID, *, expected_revision: int | None = None
) -> tuple[ProviderTool, ...]:
    provider, profile = await _active(db, ctx, profile_id, expected_revision=expected_revision)
    if "catalog" not in provider.capabilities:
        raise Unsupported("catalog")
    return validated_tools(
        provider, profile.definition_key, await checked(provider.list_tools(profile))
    )


async def _receipt(
    provider: ConnectionProvider,
    profile: Profile,
    idempotency_key: str,
    *,
    deadline: float | None = None,
) -> ToolResult | None:
    if "execution_lookup" not in provider.capabilities:
        return None
    if deadline is not None and deadline <= asyncio.get_running_loop().time():
        return None
    try:
        async with asyncio.timeout_at(deadline):
            return await checked(provider.find_execution(profile, idempotency_key))
    except (ExternalServiceError, Unsupported, TimeoutError):
        return None


async def find_execution(
    db: AsyncSession,
    ctx: OrgContext,
    profile_id: UUID,
    idempotency_key: str,
    *,
    expected_revision: int | None = None,
) -> ToolResult | None:
    provider, profile = await _active(db, ctx, profile_id, expected_revision=expected_revision)
    return await _receipt(provider, profile, idempotency_key)


async def invoke_provider(
    db: AsyncSession,
    ctx: OrgContext,
    profile_id: UUID,
    tool: ProviderTool,
    arguments: dict[str, Any],
    *,
    idempotency_key: str,
    deadline: float | None = None,
    expected_revision: int | None = None,
) -> ToolResult:
    """Share the gateway's monotonic deadline with the optional receipt lookup."""
    if not idempotency_key.strip() or len(idempotency_key) > 256:
        raise ValidationError("invalid_idempotency_key", "도구 실행 식별자를 확인해 주세요.")
    loop = asyncio.get_running_loop()
    expired = ExternalServiceError(
        "connection_provider_deadline", "도구 실행 시간이 지나 요청을 보내지 않았습니다."
    )
    if deadline is not None and deadline <= loop.time():
        raise expired
    try:
        async with asyncio.timeout_at(deadline):
            provider, profile = await _active(
                db, ctx, profile_id, expected_revision=expected_revision
            )
    except TimeoutError:
        raise expired from None
    if "delegated" not in provider.capabilities:
        raise Unsupported("delegated")
    budget = float(PROVIDER_TIMEOUT)
    if deadline is not None:
        remaining = deadline - loop.time()
        if remaining <= 0:
            raise expired
        share = 0.75 if "execution_lookup" in provider.capabilities else 1.0
        budget = min(budget, remaining * share)
    metadata = {
        "provider_key": provider.key,
        "definition_key": profile.definition_key,
        "tool_key": tool.key,
    }
    try:
        async with asyncio.timeout(budget):
            result = await provider.invoke(
                profile, tool, arguments, idempotency_key=idempotency_key
            )
    except Unsupported:
        raise
    except Exception:
        result = await _receipt(provider, profile, idempotency_key, deadline=deadline)
        if result is None:
            await record(
                db,
                ctx,
                profile_id,
                audit_actions.CONNECTION_TOOL_EXECUTE,
                {**metadata, "result": "unknown"},
                outcome="failure",
            )
            raise UnknownExecution from None
    await record(
        db,
        ctx,
        profile_id,
        audit_actions.CONNECTION_TOOL_EXECUTE,
        {**metadata, "result": "error" if result.is_error else "ok"},
        outcome="failure" if result.is_error else "success",
    )
    return result
