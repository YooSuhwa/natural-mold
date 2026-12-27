"""Per-user account selection, display and disconnection."""

from __future__ import annotations

from collections.abc import Sequence
from typing import Literal
from uuid import UUID

from fastapi import HTTPException
from sqlalchemy import or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.authz import audit_actions
from app.authz.credential_binding_scope import my_bindings, my_profiles
from app.authz.credential_usage import require_credential_unused
from app.authz.org_context import OrgContext
from app.authz.private_actor import require_private_actor
from app.authz.service import AuthzService
from app.config import settings
from app.credentials.service import get_for_user
from app.exceptions import (
    AppError,
    ConflictError,
    ExternalServiceError,
    NotFoundError,
    ValidationError,
)
from app.models.connection_profile import ConnectionProfile
from app.models.organization import Tenant
from app.models.resource_credential_binding import ResourceCredentialBinding as Binding
from app.models.user import User
from app.schemas.connection import (
    CatalogItem,
    ConnectionCatalog,
    ConnectionRemoved,
    ConnectionUse,
    ConnectionView,
    EditConnection,
)
from app.services.credential_binding_service import describe_credential_conflict, target_name

from .contracts import Unsupported
from .registry import external_providers, get_provider
from .service import (
    checked,
    enabled_in,
    owned_profile,
    provider_profile,
    record,
    require_profiles,
    require_provider,
)
from .versioning import IfMatch


async def catalog(db: AsyncSession, ctx: OrgContext) -> ConnectionCatalog:
    if not settings.connection_profiles_enabled:
        return ConnectionCatalog(enabled=False, items=[])
    await require_private_actor(db, ctx)
    policy = await db.scalar(
        select(Tenant.settings).where(Tenant.id == ctx.tenant_id, Tenant.status == "active")
    )
    return ConnectionCatalog(
        enabled=True,
        items=[
            CatalogItem(
                provider_key=provider.key,
                name=provider.name,
                definition_key=key,
                display_name=label,
            )
            for provider in external_providers()
            if enabled_in(policy, provider.key)
            for key, label in provider.definitions.items()
        ],
    )


async def lock_owner(db: AsyncSession, ctx: OrgContext) -> None:
    """Take the same lock, in the same order, as credential_binding_service.bind."""
    require_profiles()
    await require_private_actor(db, ctx)
    await db.scalar(select(User.id).filter_by(id=ctx.user_id).with_for_update())


async def lock_current_profile(
    db: AsyncSession, ctx: OrgContext, profile_id: UUID, match: IfMatch
) -> ConnectionProfile:
    await lock_owner(db, ctx)
    row = await owned_profile(db, ctx, profile_id, lock=True)
    await match.require(db, ctx)
    return row


async def ensure_label(
    db: AsyncSession,
    ctx: OrgContext,
    provider_key: str,
    definition_key: str,
    label: str,
    *,
    exclude: UUID | None = None,
) -> None:
    query = select(ConnectionProfile.id).where(
        my_profiles(ctx),
        ConnectionProfile.definition_key == definition_key,
        ConnectionProfile.provider_key == provider_key,
        ConnectionProfile.label == label,
    )
    if exclude:
        query = query.where(ConnectionProfile.id != exclude)
    if await db.scalar(query) is not None:
        raise ConflictError(
            "connection_label_taken",
            "이 서비스에 같은 이름의 연결이 있습니다. 다른 이름을 입력해 주세요.",
        )


async def _uses(
    db: AsyncSession, ctx: OrgContext, authz: AuthzService, profile: ConnectionProfile
) -> list[ConnectionUse]:
    selected = Binding.profile_id == profile.id
    if profile.credential_id is not None:
        selected = or_(
            selected,
            Binding.profile_id.is_(None) & (Binding.credential_id == profile.credential_id),
        )
    rows = await db.scalars(
        select(Binding)
        .where(my_bindings(ctx), selected)
        .order_by(Binding.resource_type, Binding.resource_id)
    )
    uses: list[ConnectionUse] = []
    for row in rows:
        name = await target_name(db, ctx, authz, row.resource_type, row.resource_id)
        uses.append(
            ConnectionUse.model_validate(
                {
                    "resource_type": row.resource_type,
                    "resource_id": row.resource_id,
                    "resource_name": name,
                    "is_default": row.is_default,
                }
            )
        )
    return uses


async def view(
    db: AsyncSession, ctx: OrgContext, authz: AuthzService, row: ConnectionProfile
) -> ConnectionView:
    result = ConnectionView.model_validate(row)
    result.used_by = await _uses(db, ctx, authz, row)
    if row.provider_key == "moldy" and row.credential_id is not None:
        try:
            result.status = await get_provider("moldy").status(
                provider_profile(db, ctx, row, authz=authz)
            )
        except (AppError, HTTPException) as error:
            status = error.status if isinstance(error, AppError) else error.status_code
            if status not in (403, 404):
                raise
            result.status = "revoked"
    return result


async def list_profiles(
    db: AsyncSession, ctx: OrgContext, authz: AuthzService, definition_key: str | None
) -> list[ConnectionView]:
    require_profiles()
    await require_private_actor(db, ctx)
    query = select(ConnectionProfile).where(my_profiles(ctx))
    if definition_key is not None:
        query = query.where(ConnectionProfile.definition_key == definition_key)
    rows = (await db.scalars(query.order_by(ConnectionProfile.label, ConnectionProfile.id))).all()
    return [await view(db, ctx, authz, row) for row in rows]


async def _other_accounts(
    db: AsyncSession, ctx: OrgContext, row: ConnectionProfile
) -> Sequence[ConnectionProfile]:
    return (
        await db.scalars(
            select(ConnectionProfile)
            .where(
                my_profiles(ctx),
                ConnectionProfile.provider_key == row.provider_key,
                ConnectionProfile.definition_key == row.definition_key,
                ConnectionProfile.id != row.id,
                ConnectionProfile.external_account_ref.is_not(None),
            )
            .with_for_update()
        )
    ).all()


async def set_initial_default(db: AsyncSession, ctx: OrgContext, row: ConnectionProfile) -> None:
    if row.provider_key != "moldy" and row.external_account_ref is None:
        row.is_default = not await _other_accounts(db, ctx, row)


async def edit_profile(
    db: AsyncSession,
    ctx: OrgContext,
    authz: AuthzService,
    profile_id: UUID,
    patch: EditConnection,
    *,
    match: IfMatch,
) -> ConnectionView:
    row = await lock_current_profile(db, ctx, profile_id, match)
    previous = row.is_default
    if patch.label is not None:
        await ensure_label(
            db, ctx, row.provider_key, row.definition_key, patch.label, exclude=row.id
        )
        row.label = patch.label
    if patch.is_default is not None:
        if row.provider_key == "moldy":
            raise ValidationError(
                "connection_default_per_resource",
                "몰디 연결은 도구 설정에서 기본 계정을 선택해 주세요.",
            )
        if patch.is_default:
            await require_provider(db, ctx.tenant_id, row.provider_key)
            if row.status != "active" or not row.external_account_ref:
                raise ConflictError("connection_inactive", "로그인을 완료한 계정을 선택해 주세요.")
            for other in await _other_accounts(db, ctx, row):
                if other.is_default:
                    other.is_default = False
                    other.revision += 1
            await db.flush()
        row.is_default = patch.is_default
    row.revision += 1
    await record(
        db,
        ctx,
        row.id,
        audit_actions.CONNECTION_UPDATE,
        {
            "provider_key": row.provider_key,
            "label_changed": patch.label is not None,
            "default_before": previous,
            "default_after": row.is_default,
        },
    )
    await db.flush()
    return await view(db, ctx, authz, row)


async def disconnect(
    db: AsyncSession, ctx: OrgContext, authz: AuthzService, profile_id: UUID, *, match: IfMatch
) -> ConnectionRemoved:
    row = await lock_current_profile(db, ctx, profile_id, match)
    uses = await _uses(db, ctx, authz, row)
    if uses:
        raise AppError(
            "connection_in_use",
            "사용 중인 도구에서 먼저 이 연결을 해제해 주세요.",
            409,
            {"resources": [use.model_dump(mode="json") for use in uses]},
        )
    may_revoke = row.external_account_ref is not None
    if row.credential_id:
        credential = await get_for_user(db, row.credential_id, ctx)
        may_revoke = credential is not None
        if credential is not None:
            async with describe_credential_conflict(db, ctx, authz):
                await require_credential_unused(db, credential, authz, viewer_id=ctx.user_id)
    revoked: bool | Literal["unsupported"] = "unsupported"
    if may_revoke:
        try:
            provider = get_provider(row.provider_key)
            if "revoke" in provider.capabilities:
                revoked = await checked(
                    provider.revoke(provider_profile(db, ctx, row, authz=authz))
                )
        except (Unsupported, NotFoundError):
            revoked = "unsupported"
        except ExternalServiceError:
            revoked = False
    await record(
        db,
        ctx,
        row.id,
        audit_actions.CONNECTION_REVOKE,
        {
            "provider_key": row.provider_key,
            "revoked_upstream": revoked,
        },
    )
    await db.delete(row)
    await db.flush()
    return ConnectionRemoved(revoked_upstream=revoked)
