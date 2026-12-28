"""Bind profile sign-ins to the same membership and owner in all OAuth phases."""

from uuid import UUID

from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.sql.elements import ColumnElement

from app.authz.credential_binding_scope import my_profiles
from app.authz.org_context import OrgContext
from app.models.connection_profile import ConnectionProfile
from app.models.credential import Credential
from app.models.credential_oauth_state import CredentialOAuthState


def my_profile_state(ctx: OrgContext, profile_id: UUID) -> ColumnElement[bool]:
    return (CredentialOAuthState.user_id == ctx.user_id) & (
        CredentialOAuthState.profile_id == profile_id
    )


def external_callback_owner() -> ColumnElement[bool]:
    return (
        CredentialOAuthState.credential_id.is_(None)
        & (ConnectionProfile.user_id == CredentialOAuthState.user_id)
        & (ConnectionProfile.provider_key != "moldy")
    )


async def lock_local_credential(db: AsyncSession, ctx: OrgContext, profile_id: UUID) -> None:
    """Direct edits lock the credential before updating its profiles. Keep this order here."""
    await db.scalar(
        select(Credential.id)
        .join(ConnectionProfile, ConnectionProfile.credential_id == Credential.id)
        .where(
            my_profiles(ctx),
            ConnectionProfile.id == profile_id,
            ConnectionProfile.provider_key == "moldy",
            Credential.tenant_id == ctx.tenant_id,
            Credential.org_id == ctx.org_id,
        )
        .with_for_update(of=Credential)
    )


async def sync_local_status(
    db: AsyncSession, credential: Credential, *, activated: UUID | None = None
) -> None:
    """Keep local accounts consistent after changing a credential outside a profile."""
    if credential.tenant_id is None or credential.org_id is None:
        return
    status = {"disabled": "revoked", "active": "active"}.get(credential.status, "auth_needed")
    change = update(ConnectionProfile).where(
        ConnectionProfile.provider_key == "moldy",
        ConnectionProfile.credential_id == credential.id,
        ConnectionProfile.tenant_id == credential.tenant_id,
        ConnectionProfile.org_id == credential.org_id,
        ConnectionProfile.definition_key == credential.definition_key,
        ConnectionProfile.status != status,
    )
    if activated is not None:
        change = change.where(ConnectionProfile.id != activated)
    await db.execute(change.values(status=status, revision=ConnectionProfile.revision + 1))
