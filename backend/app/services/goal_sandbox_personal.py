"""Personal Docker reuse. Never synthesize an operator report or an organization grant."""

from typing import Final
from uuid import NAMESPACE_URL, uuid5

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import settings
from app.models.organization import Organization, Tenant, TenantMember
from app.models.user import User
from app.storage.paths import DEFAULT_TENANT_ID

_DEFAULT_ORG: Final = uuid5(NAMESPACE_URL, "moldy/default-organization")

# Exact offline generators shipped in the backend. A package update requires review.
LOCAL_PACKAGES: Final = {
    "docx-document": "087800f5f12af3ffa443235ab08791273d460f5bd4ecde117c102ec8442abefe",
    "pptx-presentation": "19e761df7bff2dac89668166761ab11376d44b0faa004fd221a06f83c47f37ba",
    "xlsx-spreadsheet": "ec1891b05b8f77662dd2e895c5b83d762ed099e7edf79ecec4ddc5bcc46cc42c",
}


async def personal_workspace(db: AsyncSession, org: Organization | None) -> bool:
    """Check again on use and sweep. Even removed members disqualify shared installs."""
    if not settings.personal_docker or org is None or not org.is_default or org.status != "active":
        return False
    tenant = await db.get(Tenant, org.tenant_id, populate_existing=True)
    if tenant is None or tenant.status != "active":
        return False
    personal = tenant.settings.get("kind") == "personal"
    if not personal and not (
        settings.deployment_mode == "single_tenant"
        and settings.registration_policy == "default_org"
        and settings.authz_mode == "legacy"
        and not settings.db_rls_enabled
        and tenant.id == DEFAULT_TENANT_ID
        and tenant.slug == "moldy-default"
        and tenant.name == "기본 회사"
        and not tenant.settings.keys() - {"_migration_m82"}
        and org.id == _DEFAULT_ORG
        and org.slug == "default"
        and org.name == "기본 조직"
    ):
        return False
    if await db.scalar(
        select(Organization.id)
        .where(Organization.tenant_id == tenant.id, Organization.id != org.id)
        .limit(1)
    ):
        return False
    members = (
        await db.execute(
            select(TenantMember.user_id, TenantMember.status)
            .where(TenantMember.tenant_id == tenant.id)
            .limit(2)
        )
    ).all()
    if len(members) != 1 or members[0].status != "active":
        return False
    if personal:
        return org.created_by == members[0].user_id
    # The legacy bootstrap company has no "personal" marker. Only accept the original
    # account, before any additional accounts exist. Verified signups are not superusers.
    users = (await db.execute(select(User.id, User.is_active).limit(2))).all()
    return len(users) == 1 and users[0] == (members[0].user_id, True)
