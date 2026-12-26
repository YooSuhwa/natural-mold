"""Optimistic concurrency for an owner's account list and its tool selections."""

from __future__ import annotations

from dataclasses import dataclass
from uuid import UUID

from sqlalchemy import and_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.authz.credential_binding_scope import binding_of, my_bindings, my_profiles
from app.authz.error_codes import authorization_error
from app.authz.org_context import OrgContext
from app.authz.scoping import private_scope_predicate
from app.execution_digest import digest
from app.models.connection_profile import ConnectionProfile as Profile
from app.models.credential import Credential
from app.models.resource_credential_binding import ResourceCredentialBinding as Binding
from app.schemas.connection import ConnectionResource


async def binding_version(
    db: AsyncSession, ctx: OrgContext, *, target: tuple[str, UUID] | None = None
) -> str:
    query = select(
        Binding.id,
        Binding.resource_type,
        Binding.resource_id,
        Binding.profile_id,
        Binding.credential_id,
        Binding.is_default,
        Binding.updated_at,
    ).where(my_bindings(ctx))
    if target:
        query = query.where(binding_of(*target))
    rows = await db.execute(query.order_by(Binding.id))
    return digest([[str(value) for value in row] for row in rows])


async def selection_changed(
    db: AsyncSession, ctx: OrgContext, resource: ConnectionResource | None, expected: str | None
) -> bool:
    if resource is None or expected is None:
        return False
    return expected != await binding_version(db, ctx, target=(resource.type, resource.id))


async def etag(db: AsyncSession, ctx: OrgContext) -> str:
    """All filters and both API surfaces describe the same private selection."""
    query = (
        select(
            Profile.id,
            Profile.revision,
            Profile.credential_revision,
            Profile.status,
            Profile.is_default,
            Profile.credential_id,
            Credential.updated_at,
            Credential.status,
        )
        .outerjoin(
            Credential,
            and_(
                Profile.credential_id == Credential.id,
                private_scope_predicate(Credential, ctx),
            ),
        )
        .where(my_profiles(ctx))
        .order_by(Profile.id)
    )
    rows = await db.execute(query)
    version = digest(
        [
            "connections-v1",
            str(ctx.tenant_id),
            str(ctx.org_id),
            str(ctx.user_id),
            [[str(value) for value in row] for row in rows],
            await binding_version(db, ctx),
        ]
    )
    return f'"{version}"'


@dataclass(frozen=True, slots=True)
class IfMatch:
    """A write from an HTTP client, including a client that omitted the header."""

    supplied: str | None
    legacy: bool = False

    async def require(self, db: AsyncSession, ctx: OrgContext) -> None:
        if self.supplied is None and self.legacy:
            return
        if self.supplied is None or self.supplied.strip() != await etag(db, ctx):
            raise authorization_error("stale_version")
