"""Detached private operations derive scope only from their persisted target row."""

from dataclasses import dataclass
from uuid import UUID

from sqlalchemy import ColumnElement, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.authz.org_context import OrgContext, active_memberships, resolve_org_context
from app.exceptions import AppError
from app.models.organization import Organization, Tenant, TenantMember
from app.models.user import User


@dataclass(frozen=True, slots=True)
class PrivateResourceActor:
    user_id: UUID
    org_id: UUID
    tenant_id: UUID


@dataclass(frozen=True, slots=True)
class PersistedActor:
    id: UUID
    is_super_user: bool


async def require_private_actor(db: AsyncSession, context: OrgContext) -> None:
    """Refresh a captured scope before reads without flushing staged resource writes."""
    with db.no_autoflush:
        await resolve_private_actor(
            db, PrivateResourceActor(context.user_id, context.org_id, context.tenant_id)
        )


async def resolve_private_actor(db: AsyncSession, resource: PrivateResourceActor) -> OrgContext:
    """Reload account/membership; saved preferences never select a detached task's org."""
    with db.no_autoflush:
        user = await db.scalar(
            select(User)
            .where(User.id == resource.user_id)
            .execution_options(populate_existing=True)
        )
        if user is None or not user.is_active:
            raise AppError(code="not_found", message="리소스를 찾을 수 없습니다", status=404)
        actor = PersistedActor(id=user.id, is_super_user=user.is_super_user)
        context = await resolve_org_context(db, actor, cookie=str(resource.org_id))
        if context.tenant_id != resource.tenant_id:
            raise AppError(code="not_found", message="리소스를 찾을 수 없습니다", status=404)
        return context


def private_actor_current_predicate(resource: PrivateResourceActor) -> ColumnElement[bool]:
    """What ``resolve_private_actor`` decides, as a predicate: the account is active, both
    memberships are, and the organization and its company are active and are the ones the
    scope names."""
    return (
        active_memberships(resource.user_id)
        .join(User, User.id == TenantMember.user_id)
        .where(
            User.is_active.is_(True),
            Organization.id == resource.org_id,
            Organization.status == "active",
            Tenant.id == resource.tenant_id,
            Tenant.status == "active",
        )
        .with_only_columns(Organization.id)
        .exists()
    )


async def private_actor_is_current(db: AsyncSession, resource: PrivateResourceActor) -> bool:
    """One statement and a yes or no, for a caller that keeps the scope it already has."""
    with db.no_autoflush:
        return bool(await db.scalar(select(private_actor_current_predicate(resource))))
