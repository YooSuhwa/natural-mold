"""Per-user connections to ``per_user`` tools and MCP servers (plan 9.x, 11.3, S23; F-04).

``CRUD /api/credential-bindings`` is ``SELF`` + target ``can_use`` + credential
``can_use``: the caller connects one of their own (or shared-to-them) credentials to a
tool or MCP server they may use. Runs resolve these rows in
``app.credentials.run_resolution`` (F-05).
"""

from __future__ import annotations

import uuid
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import HTTPException, Request
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.authz import audit_actions
from app.authz.credential_binding_scope import CredentialInUse, binding_of, my_bindings, my_profiles
from app.authz.error_codes import authorization_error
from app.authz.org_context import OrgContext
from app.authz.private_actor import require_private_actor
from app.authz.resource_gate import require_same_org
from app.authz.service import AuthzService
from app.config import settings
from app.connections.versioning import IfMatch
from app.credentials.registry import registry as credential_registry
from app.credentials.validation import require_credential_use
from app.exceptions import AppError, ConflictError
from app.models.connection_profile import ConnectionProfile
from app.models.credential import Credential
from app.models.mcp_server import McpServer
from app.models.resource_credential_binding import BINDING_RESOURCE_TYPES
from app.models.resource_credential_binding import ResourceCredentialBinding as Binding
from app.models.tool import Tool
from app.models.user import User
from app.services import audit_service, mcp_service, tool_service
from app.tools.registry import registry as tool_registry

Target = Tool | McpServer


async def load_target(
    db: AsyncSession,
    ctx: OrgContext,
    authz: AuthzService,
    resource_type: str,
    resource_id: uuid.UUID,
    permission: str = "can_use",
) -> Target:
    """The tool or MCP server for ``permission`` (hidden or foreign: its 404)."""
    if resource_type == "tool":
        return await tool_service.load_owned(
            db, resource_id, ctx, authz=authz, permission=permission
        )
    return await mcp_service.load_owned(db, resource_id, ctx, authz=authz, permission=permission)


async def target_name(
    db: AsyncSession,
    ctx: OrgContext,
    authz: AuthzService,
    resource_type: str,
    resource_id: uuid.UUID,
) -> str | None:
    if resource_type not in BINDING_RESOURCE_TYPES:
        return None
    try:
        target = await load_target(db, ctx, authz, resource_type, resource_id)
    except (HTTPException, AppError) as error:
        status = error.status if isinstance(error, AppError) else error.status_code
        if status not in (403, 404):
            raise
        return None
    return target.name


@asynccontextmanager
async def describe_credential_conflict(
    db: AsyncSession, ctx: OrgContext, authz: AuthzService
) -> AsyncIterator[None]:
    try:
        yield
    except CredentialInUse as error:
        resources: list[dict[str, object]] = []
        if error.viewer_id == ctx.user_id:
            for use in error.uses:
                name = None
                if use.binding_scope in (None, (ctx.org_id, ctx.tenant_id)):
                    name = await target_name(db, ctx, authz, use.resource_type, use.resource_id)
                resources.append(use.detail(name))
        error.details = {"resources": resources}
        raise


def accepted_definition_keys(target: Target) -> frozenset[str]:
    """Types a ``per_user`` resource may require: the tool definition's, or (MCP) any
    registered credential definition."""
    if isinstance(target, Tool):
        definition = tool_registry.get(target.definition_key)
        return frozenset(definition.credential_definition_keys if definition else ())
    return frozenset(definition.key for definition in credential_registry.all())


def accepted_types(target: Target) -> frozenset[str]:
    """A connection must have the resource's recorded type (none recorded: nothing)."""
    key = target.credential_definition_key
    return frozenset({key}) if key and key in accepted_definition_keys(target) else frozenset()


async def list_mine(
    db: AsyncSession, ctx: OrgContext, resource_type: str | None = None
) -> list[Binding]:
    query = select(Binding).where(my_bindings(ctx))
    if resource_type is not None:
        query = query.where(Binding.resource_type == resource_type)
    rows = await db.scalars(query.order_by(Binding.created_at, Binding.id))
    return list(rows)


async def count_for(db: AsyncSession, resource_type: str, resource_id: uuid.UUID) -> int:
    query = select(func.count()).select_from(Binding).where(binding_of(resource_type, resource_id))
    return int(await db.scalar(query) or 0)


async def _mine(
    db: AsyncSession,
    ctx: OrgContext,
    resource_type: str,
    resource_id: uuid.UUID,
    profile_id: uuid.UUID | None = None,
) -> Binding | None:
    choice = Binding.profile_id == profile_id if profile_id else Binding.is_default.is_(True)
    return await db.scalar(
        select(Binding)
        .where(my_bindings(ctx), binding_of(resource_type, resource_id), choice)
        .with_for_update()
    )


async def _credential(
    db: AsyncSession, ctx: OrgContext, authz: AuthzService, target: Target, cid: uuid.UUID
) -> Credential:
    credential = await require_credential_use(db, credential_id=cid, context=ctx, authz=authz)
    if credential is None:
        raise authorization_error("not_found")
    require_same_org(authz, credential, ctx.org_id)
    accepted = accepted_types(target)
    if credential.definition_key not in accepted:
        raise authorization_error("credential_type_mismatch", {"accepted": sorted(accepted)})
    if not _connectable(credential):
        raise authorization_error("credential_unusable", {"status": credential.status})
    return credential


_SIGN_IN_AGAIN = frozenset({"auth_needed", "expired"})


def _connectable(credential: Credential) -> bool:
    """Active, or an OAuth credential the caller is signing in again (the card binds it
    while the sign-in runs). A turned-off credential stays off until its owner turns it on."""
    if credential.status == "active":
        return True
    definition = credential_registry.get(credential.definition_key)
    oauth = definition is not None and definition.pre_authentication is not None
    return oauth and credential.status in _SIGN_IN_AGAIN


async def _legacy_profile(db: AsyncSession, ctx: OrgContext, credential: Credential) -> uuid.UUID:
    group = select(ConnectionProfile).where(
        my_profiles(ctx),
        ConnectionProfile.provider_key == "moldy",
        ConnectionProfile.definition_key == credential.definition_key,
    )
    profile = await db.scalar(
        group.where(ConnectionProfile.credential_id == credential.id)
        .order_by(ConnectionProfile.created_at, ConnectionProfile.id)
        .with_for_update()
    )
    if profile is not None:
        if profile.status == "revoked":
            raise authorization_error("credential_unusable", {"status": profile.status})
        return profile.id
    names = set(await db.scalars(group.with_only_columns(ConnectionProfile.label)))
    base = credential.name[:70]
    label = base
    counter = 1
    while label in names:
        counter += 1
        label = f"{base} {counter}"
    profile = ConnectionProfile(
        tenant_id=ctx.tenant_id,
        org_id=ctx.org_id,
        user_id=ctx.user_id,
        credential_id=credential.id,
        definition_key=credential.definition_key,
        label=label,
        status="active" if credential.status == "active" else "auth_needed",
    )
    db.add(profile)
    await db.flush()
    return profile.id


async def bind(
    db: AsyncSession,
    ctx: OrgContext,
    authz: AuthzService,
    *,
    resource_type: str,
    resource_id: uuid.UUID,
    credential_id: uuid.UUID | None = None,
    profile_id: uuid.UUID | None = None,
    is_default: bool = True,
    request: Request | None = None,
    match: IfMatch | None = None,
) -> Binding:
    target = await load_target(db, ctx, authz, resource_type, resource_id)
    if target.credential_mode != "per_user":
        raise authorization_error("credential_mode_not_per_user")
    if (profile_id is None) == (credential_id is None):
        raise authorization_error("not_found")
    if not settings.connection_profiles_enabled and (profile_id or not is_default):
        raise ConflictError("connection_profiles_disabled", "연결 프로필 사용이 꺼져 있습니다.")
    if match and not match.legacy:
        await require_private_actor(db, ctx)
    await db.scalar(select(User.id).filter_by(id=ctx.user_id).with_for_update())
    legacy = profile_id is None
    if profile_id is not None:
        profile = await db.scalar(
            select(ConnectionProfile)
            .where(my_profiles(ctx), ConnectionProfile.id == profile_id)
            .with_for_update()
        )
        if profile is None or profile.provider_key != "moldy" or not profile.credential_id:
            raise authorization_error("not_found")
        if profile.status != "active":
            raise authorization_error("credential_unusable", {"status": profile.status})
        credential_id = profile.credential_id
    if credential_id is None:
        raise authorization_error("not_found")
    if match:
        await match.require(db, ctx)
    credential = await _credential(db, ctx, authz, target, credential_id)
    if legacy and settings.connection_profiles_enabled:
        profile_id = await _legacy_profile(db, ctx, credential)
    current = await _mine(db, ctx, resource_type, resource_id)
    row = await _mine(db, ctx, resource_type, resource_id, profile_id) if profile_id else current
    previous = current.credential_id if current is not None and is_default else None
    if legacy and is_default and row is None:
        row = current
    if is_default and current is not None and current is not row:
        current.is_default = False
        await db.flush()
    if row is None:
        row = Binding(
            org_id=ctx.org_id,
            tenant_id=ctx.tenant_id,
            user_id=ctx.user_id,
            resource_type=resource_type,
            resource_id=resource_id,
        )
        db.add(row)
    row.credential_id = credential.id
    row.profile_id = profile_id
    row.is_default = is_default
    try:
        await db.flush()
    except IntegrityError as exc:
        raise ConflictError(
            "connection_changed", "연결이 변경되었습니다. 다시 선택해 주세요."
        ) from exc
    await _audit(db, ctx, audit_actions.CREDENTIAL_BINDING_CREATE, row, request, previous)
    return row


async def unbind(
    db: AsyncSession,
    ctx: OrgContext,
    *,
    resource_type: str,
    resource_id: uuid.UUID,
    profile_id: uuid.UUID | None = None,
    request: Request | None = None,
    match: IfMatch | None = None,
) -> None:
    """Only the caller's own row; no target check (access may already be gone)."""
    if match and not match.legacy:
        await require_private_actor(db, ctx)
    await db.scalar(select(User.id).filter_by(id=ctx.user_id).with_for_update())
    row = await _mine(db, ctx, resource_type, resource_id, profile_id)
    if row is None:
        raise authorization_error("not_found")
    if match:
        await match.require(db, ctx)
    await _audit(db, ctx, audit_actions.CREDENTIAL_BINDING_DELETE, row, request, None)
    await db.delete(row)
    await db.flush()


async def _audit(
    db: AsyncSession,
    ctx: OrgContext,
    action: str,
    row: Binding,
    request: Request | None,
    replaced: uuid.UUID | None,
) -> None:
    metadata = {
        "org_id": str(ctx.org_id),
        "resource_type": row.resource_type,
        "resource_id": str(row.resource_id),
        "credential_id": str(row.credential_id),
        "profile_id": str(row.profile_id) if row.profile_id else None,
        "is_default": row.is_default,
    }
    if replaced is not None:
        metadata["replaced_credential_id"] = str(replaced)
    await audit_service.record_event(
        db,
        actor_type="user",
        actor_user_id=ctx.user_id,
        action=action,
        target_type=row.resource_type,
        target_id=row.resource_id,
        outcome="success",
        request=request,
        metadata=metadata,
        tenant_id=ctx.tenant_id,
        org_id=ctx.org_id,
    )


__all__ = [
    "accepted_definition_keys",
    "accepted_types",
    "bind",
    "count_for",
    "describe_credential_conflict",
    "list_mine",
    "load_target",
    "target_name",
    "unbind",
]
