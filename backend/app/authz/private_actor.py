"""Detached private operations derive scope only from their persisted target row."""

from dataclasses import dataclass
from uuid import UUID

from sqlalchemy import ColumnElement, Exists, Select, and_, literal_column, select, text
from sqlalchemy.ext.asyncio import AsyncSession

from app.authz.org_context import OrgContext, active_memberships, context_from_membership
from app.authz.scoping import RequiredPrivateScopedModel
from app.exceptions import AppError
from app.models.organization import Organization, OrganizationMember, Tenant, TenantMember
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
        if not db.identity_map or not any(
            db.identity_key(model, row_id) in db.identity_map
            for model, row_id in (
                (User, resource.user_id),
                (Organization, resource.org_id),
                (Tenant, resource.tenant_id),
            )
        ):
            operator = await db.scalar(current_private_actor(resource))
            if operator is not None:
                return OrgContext(resource.org_id, resource.tenant_id, resource.user_id, operator)
        membership = (
            await db.execute(
                active_memberships(resource.user_id)
                .join(User, User.id == TenantMember.user_id)
                .add_columns(User)
                .where(Organization.id == resource.org_id)
                .execution_options(populate_existing=True)
            )
        ).one_or_none()
        if membership is None:
            if await db.scalar(select(User.is_active).where(User.id == resource.user_id)):
                raise AppError(code="forbidden", message="권한이 없습니다", status=403)
            raise AppError(code="not_found", message="리소스를 찾을 수 없습니다", status=404)
        organization, tenant, user = membership
        if not user.is_active:
            raise AppError(code="not_found", message="리소스를 찾을 수 없습니다", status=404)
        context = context_from_membership(user, organization, tenant)
        if context.tenant_id != resource.tenant_id:
            raise AppError(code="not_found", message="리소스를 찾을 수 없습니다", status=404)
        return context


def current_private_actor(resource: PrivateResourceActor) -> Select[tuple[bool]]:
    """Select the operator flag only while the exact account and both memberships are current."""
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
        .with_only_columns(User.is_super_user)
    )


def private_actor_current_predicate(resource: PrivateResourceActor) -> ColumnElement[bool]:
    return current_private_actor(resource).exists()


def exists_per_row(*criteria: ColumnElement[bool]) -> Exists:
    """``EXISTS`` of one row's own rows that PostgreSQL runs per outer row. Otherwise the
    planner may run it once for all outer rows (a hashed subplan), which reads every row of
    the table that meets the rest of the conditions, every company's, however few outer
    rows there are. ``OFFSET 0`` keeps the subquery as written."""
    return select(text("*")).where(*criteria).offset(literal_column("0")).exists()


def private_actor_current_rows(model: type[RequiredPrivateScopedModel]) -> ColumnElement[bool]:
    """``private_actor_current_predicate`` for each ``model`` row's own user, organization
    and company: the same conditions as ``current_private_actor``, so a job finds the rows
    whose actor is gone in one statement. The row's own ids pin a single row of each table,
    so each table is its own check, run per row (``exists_per_row``): tables joined only
    through the row would pair every member of an organization with every member of its
    company, and a check run once for all rows reads every company's members."""
    return and_(
        exists_per_row(User.id == model.user_id, User.is_active.is_(True)),
        exists_per_row(
            Organization.id == model.org_id,
            Organization.tenant_id == model.tenant_id,
            Organization.status == "active",
        ),
        exists_per_row(Tenant.id == model.tenant_id, Tenant.status == "active"),
        exists_per_row(
            OrganizationMember.org_id == model.org_id,
            OrganizationMember.user_id == model.user_id,
            OrganizationMember.tenant_id == model.tenant_id,
            OrganizationMember.status == "active",
        ),
        exists_per_row(
            TenantMember.tenant_id == model.tenant_id,
            TenantMember.user_id == model.user_id,
            TenantMember.status == "active",
        ),
    )


async def private_actor_is_current(db: AsyncSession, resource: PrivateResourceActor) -> bool:
    """One statement and a yes or no, for a caller that keeps the scope it already has."""
    with db.no_autoflush:
        return bool(await db.scalar(select(private_actor_current_predicate(resource))))
