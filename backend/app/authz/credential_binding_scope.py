"""Ownership and cleanup of per-user connections (``resource_credential_bindings``; F-04).

A connection belongs to one caller in one organization. It is removed with its resource
or credential, and when its caller leaves the organization.
"""

from typing import Any, cast
from uuid import UUID

from sqlalchemy import CursorResult, case, delete, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.sql.elements import ColumnElement

from app.authz.connection_pins import resource_profiles
from app.authz.org_context import OrgContext
from app.models.connection_profile import ConnectionProfile
from app.models.credential import Credential
from app.models.marketplace import SkillCredentialBinding
from app.models.mcp_server import McpServer
from app.models.resource_credential_binding import ResourceCredentialBinding as Binding
from app.models.tool import Tool


def my_profiles(ctx: OrgContext) -> ColumnElement[bool]:
    return (
        (ConnectionProfile.user_id == ctx.user_id)
        & (ConnectionProfile.org_id == ctx.org_id)
        & (ConnectionProfile.tenant_id == ctx.tenant_id)
    )


def my_bindings(ctx: OrgContext) -> ColumnElement[bool]:
    return (
        (Binding.user_id == ctx.user_id)
        & (Binding.org_id == ctx.org_id)
        & (Binding.tenant_id == ctx.tenant_id)
    )


def account_bindings(ctx: OrgContext, user_id: UUID) -> ColumnElement[bool]:
    """One run account's connections in the run's organization (F-05: the caller for
    caller-identity runs, the agent owner for fixed runs)."""
    return (
        (Binding.user_id == user_id)
        & (Binding.org_id == ctx.org_id)
        & (Binding.tenant_id == ctx.tenant_id)
    )


def selected_binding(profile_id: UUID | None = None) -> ColumnElement[bool]:
    chosen = (
        Binding.is_default.is_(True) if profile_id is None else Binding.profile_id == profile_id
    )
    return chosen & available_profile()


def selected_resources() -> ColumnElement[bool]:
    pinned = [
        (binding_of(kind, resource), Binding.profile_id == profile)
        for kind, resource, profile in resource_profiles()
    ]
    if not pinned:
        return selected_binding()
    return case(*pinned, else_=Binding.is_default.is_(True)) & available_profile()


def available_profile() -> ColumnElement[bool]:
    profile = ConnectionProfile
    return Binding.profile_id.is_(None) | (
        select(profile.id)
        .where(
            profile.id == Binding.profile_id,
            profile.tenant_id == Binding.tenant_id,
            profile.org_id == Binding.org_id,
            profile.user_id == Binding.user_id,
            profile.provider_key == "moldy",
            profile.credential_id == Binding.credential_id,
            profile.status.in_(("active", "auth_needed")),
        )
        .correlate(Binding)
        .exists()
    )


def binding_of(resource_type: str, resource_id: UUID) -> ColumnElement[bool]:
    return (Binding.resource_type == resource_type) & (Binding.resource_id == resource_id)


async def drop_member_connections(db: AsyncSession, member: OrgContext) -> dict[str, int]:
    """Locks the credentials first, in the order a credential edit takes them. Returns how
    many it deleted, for the audit record of the exit."""
    linked = select(ConnectionProfile.credential_id).where(my_profiles(member))
    await db.scalars(
        select(Credential.id)
        .where(Credential.id.in_(linked))
        .order_by(Credential.id)
        .with_for_update()
    )
    connections = await db.execute(delete(Binding).where(my_bindings(member)))
    accounts = await db.execute(delete(ConnectionProfile).where(my_profiles(member)))
    return {
        "connections_removed": cast("CursorResult[Any]", connections).rowcount,
        "accounts_removed": cast("CursorResult[Any]", accounts).rowcount,
    }


async def drop_bindings_for(db: AsyncSession, row: object) -> None:
    """Every caller's connection to a deleted row; a credential in use is refused beforehand."""
    match row:
        case Tool():
            gone = [delete(Binding).where(binding_of("tool", row.id))]
        case McpServer():
            gone = [delete(Binding).where(binding_of("mcp_server", row.id))]
        case Credential():
            gone = [
                delete(model).where(model.credential_id == row.id)
                for model in (Binding, SkillCredentialBinding, ConnectionProfile)
            ]
        case _:
            return
    for statement in gone:
        await db.execute(statement.execution_options(synchronize_session=False))


__all__ = [
    "selected_binding",
    "selected_resources",
    "available_profile",
    "account_bindings",
    "binding_of",
    "drop_bindings_for",
    "drop_member_connections",
    "my_bindings",
    "my_profiles",
]
