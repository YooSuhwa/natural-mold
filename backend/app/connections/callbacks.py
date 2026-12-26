"""Complete only the profile, revision and optional tool selected before OAuth."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any
from uuid import UUID

from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.authz.connection_scope import lock_local_credential
from app.authz.credential_binding_scope import my_profiles
from app.authz.org_context import OrgContext
from app.authz.private_actor import PrivateResourceActor, resolve_private_actor
from app.authz.runtime import runtime_authz
from app.config import settings
from app.credentials.oauth_callback_scope import live_callback_state
from app.credentials.oauth_service import hash_oauth_state, utcnow_naive
from app.exceptions import AppError
from app.models.connection_profile import ConnectionProfile
from app.models.credential import Credential
from app.models.credential_oauth_state import CredentialOAuthState
from app.schemas.connection import ConnectionResource
from app.services import credential_binding_service as bindings

from .authorization import activate_external, record_activation
from .profiles import lock_owner
from .service import checked, owned_profile, provider_profile, require_provider
from .versioning import selection_changed


async def local_target(
    db: AsyncSession, ctx: OrgContext, pending: CredentialOAuthState, credential: Credential
) -> ConnectionProfile | None:
    if not settings.connection_profiles_enabled or pending.profile_id is None:
        return None
    await lock_owner(db, ctx)
    metadata = pending.metadata_json or {}
    if metadata.get("resource"):
        resource = ConnectionResource.model_validate(metadata["resource"])
        if await selection_changed(db, ctx, resource, metadata.get("binding_version")):
            return None
    await lock_local_credential(db, ctx, pending.profile_id)
    return await db.scalar(
        select(ConnectionProfile)
        .where(
            my_profiles(ctx),
            ConnectionProfile.id == pending.profile_id,
            ConnectionProfile.credential_id == credential.id,
            ConnectionProfile.provider_key == "moldy",
            ConnectionProfile.definition_key == credential.definition_key,
            ConnectionProfile.revision == (pending.metadata_json or {}).get("profile_revision"),
        )
        .with_for_update()
    )


async def activate_local(
    db: AsyncSession, ctx: OrgContext, row: ConnectionProfile, metadata: dict[str, Any]
) -> None:
    row.status = "active"
    row.revision += 1
    await record_activation(db, ctx, row)
    if metadata.get("resource"):
        resource = ConnectionResource.model_validate(metadata["resource"])
        await db.flush()
        await bindings.bind(
            db,
            ctx,
            runtime_authz(),
            resource_type=resource.type,
            resource_id=resource.id,
            profile_id=row.id,
        )


@dataclass(frozen=True, slots=True)
class Callback:
    connection_id: UUID
    origin: str | None
    success: bool


async def external_callback(
    db: AsyncSession, state: str, code: str | None, issuer: str | None
) -> Callback:
    pending = await live_callback_state(
        db, hash_oauth_state(state), utcnow_naive(), origin="connection"
    )
    if pending is None or pending.profile_id is None:
        raise HTTPException(status_code=400, detail="invalid or expired state")
    pending.consumed_at = utcnow_naive()
    failed = Callback(pending.profile_id, pending.return_to, False)
    if not code:
        return failed
    metadata = pending.metadata_json or {}
    try:
        actor = PrivateResourceActor(
            pending.user_id, UUID(metadata["org_id"]), UUID(metadata["tenant_id"])
        )
        ctx = await resolve_private_actor(db, actor)
        await lock_owner(db, ctx)
        row = await owned_profile(db, ctx, pending.profile_id, lock=True)
        if (
            row.provider_key == "moldy"
            or row.provider_key != metadata["provider_key"]
            or row.definition_key != metadata["definition_key"]
            or row.revision != metadata["profile_revision"]
        ):
            return failed
        provider = await require_provider(db, ctx.tenant_id, row.provider_key)
        payload = {"code": code}
        if issuer:
            payload["iss"] = issuer
        owner = provider_profile(db, ctx, row).owner
        used = await checked(
            provider.complete(owner, row.definition_key, state=state, params=payload)
        )
        await activate_external(db, ctx, row, used)
    except (AppError, HTTPException, KeyError, ValueError):
        return failed
    await record_activation(db, ctx, row)
    return Callback(row.id, pending.return_to, True)
