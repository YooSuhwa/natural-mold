from collections.abc import AsyncIterator
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.organization import Organization, OrganizationMember, Tenant, TenantMember
from app.models.user import User


async def platform_notice_recipients(db: AsyncSession) -> AsyncIterator[tuple[UUID, UUID, UUID]]:
    """Deliver each platform operator's notice to one active workspace they belong to."""
    query = (
        select(User.id, Organization.tenant_id, Organization.id)
        .join(OrganizationMember, OrganizationMember.user_id == User.id)
        .join(Organization, Organization.id == OrganizationMember.org_id)
        .join(Tenant, Tenant.id == Organization.tenant_id)
        .join(
            TenantMember, (TenantMember.tenant_id == Tenant.id) & (TenantMember.user_id == User.id)
        )
        .where(
            User.is_super_user.is_(True),
            User.is_active.is_(True),
            Organization.status == "active",
            Tenant.status == "active",
            OrganizationMember.status == "active",
            TenantMember.status == "active",
        )
        .order_by(User.id, (User.last_active_org_id == Organization.id).desc(), Organization.id)
    )
    seen = set()
    for user_id, tenant_id, org_id in await db.execute(query):
        if user_id not in seen:
            seen.add(user_id)
            yield user_id, tenant_id, org_id
