"""Ownership and cleanup of per-user connections (``resource_credential_bindings``; F-04).

A connection belongs to one caller in one organization. A resource deletion disconnects
its accounts. A credential deletion requires all of its accounts to be disconnected.
"""

from dataclasses import dataclass
from uuid import UUID

from sqlalchemy import case, delete, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.sql.elements import ColumnElement

from app.authz.connection_pins import resource_profiles
from app.authz.org_context import OrgContext
from app.exceptions import AppError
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


@dataclass(frozen=True, slots=True)
class CredentialUse:
    resource_type: str
    resource_id: UUID
    is_default: bool
    binding_scope: tuple[UUID, UUID] | None = None

    def detail(self, name: str | None = None) -> dict[str, object]:
        return {
            "resource_type": self.resource_type,
            "resource_id": str(self.resource_id),
            "is_default": self.is_default,
            **({"resource_name": name} if name else {}),
        }


class CredentialInUse(AppError):
    def __init__(self, viewer_id: UUID | None, uses: list[CredentialUse]) -> None:
        self.viewer_id = viewer_id
        self.uses = uses
        super().__init__(
            "credential_in_use",
            "이 자격 증명을 사용하는 도구의 연결을 먼저 해제해 주세요.",
            status=409,
            details={"resources": [use.detail() for use in uses]},
        )


async def require_credential_unused(
    db: AsyncSession, credential_id: UUID, *, viewer_id: UUID | None = None
) -> None:
    await db.scalar(select(Credential.id).filter_by(id=credential_id).with_for_update())
    uses: list[CredentialUse] = []
    blocked = False
    rows = await db.execute(
        select(
            Binding.user_id,
            Binding.org_id,
            Binding.tenant_id,
            Binding.resource_type,
            Binding.resource_id,
            Binding.is_default,
        ).where(Binding.credential_id == credential_id)
    )
    for user, org_id, tenant_id, kind, key, default in rows:
        blocked = True
        if user == viewer_id:
            uses.append(CredentialUse(kind, key, default, (org_id, tenant_id)))
    for kind, resource, target in (
        ("tool", Tool, Tool.id),
        ("mcp_server", McpServer, McpServer.id),
        ("skill", SkillCredentialBinding, SkillCredentialBinding.skill_id),
    ):
        attached = await db.execute(
            select(resource.user_id, target).where(resource.credential_id == credential_id)
        )
        for user, key in attached:
            blocked = True
            if user == viewer_id:
                uses.append(CredentialUse(kind, key, True))
    if blocked:
        raise CredentialInUse(viewer_id, uses)


async def remove_unused_profiles(
    db: AsyncSession, credential_id: UUID, *, viewer_id: UUID | None = None
) -> None:
    await require_credential_unused(db, credential_id, viewer_id=viewer_id)
    await db.execute(
        delete(ConnectionProfile).where(ConnectionProfile.credential_id == credential_id)
    )


async def drop_bindings_for(db: AsyncSession, row: object) -> None:
    """Drop resource bindings or require an unused credential."""
    match row:
        case Tool():
            clause = binding_of("tool", row.id)
        case McpServer():
            clause = binding_of("mcp_server", row.id)
        case Credential():
            await remove_unused_profiles(db, row.id, viewer_id=row.user_id)
            return
        case _:
            return
    await db.execute(delete(Binding).where(clause).execution_options(synchronize_session=False))


__all__ = [
    "CredentialInUse",
    "selected_binding",
    "selected_resources",
    "available_profile",
    "require_credential_unused",
    "remove_unused_profiles",
    "account_bindings",
    "binding_of",
    "drop_bindings_for",
    "my_bindings",
    "my_profiles",
]
