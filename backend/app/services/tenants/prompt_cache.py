"""Company organization selection for per-conversation OpenAI cache routing."""

from collections.abc import Mapping
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.authz import audit_actions
from app.config import settings
from app.models.organization import Organization, Tenant
from app.schemas.tenant_catalog import PromptCacheSetting
from app.services import audit_service
from app.services.tenants.catalog_common import TenantCatalogMutation, require_company_orgs
from app.services.tenants.versioning import bump_timestamp, require_current_version, utc_timestamp
from app.tenancy.admin_context import TenantAdminTarget, load_tenant_admin_context

SETTING = "openai_prompt_cache_org_ids"


def selected_orgs(values: Mapping[str, object]) -> frozenset[UUID]:
    if SETTING not in values:
        return settings.openai_prompt_cache_org_ids
    stored = values[SETTING]
    if not isinstance(stored, list):
        return frozenset()
    try:
        return frozenset(UUID(item) for item in stored if isinstance(item, str))
    except ValueError:
        return frozenset()


async def cache_setting(db: AsyncSession, tenant: Tenant) -> PromptCacheSetting:
    selected = selected_orgs(tenant.settings or {})
    ids = (
        await db.scalars(
            select(Organization.id)
            .where(
                Organization.tenant_id == tenant.id,
                Organization.status != "archived",
                Organization.id.in_(selected),
            )
            .order_by(Organization.id)
        )
        if selected
        else ()
    )
    return PromptCacheSetting(
        org_ids=list(ids),
        source="company" if SETTING in (tenant.settings or {}) else "installation",
        updated_at=utc_timestamp(tenant.updated_at),
    )


async def save_cache_setting(
    mutation: TenantCatalogMutation,
    tenant_id: UUID,
    org_ids: list[UUID] | None,
    version: str | None,
) -> PromptCacheSetting:
    db = mutation.db
    ctx = await load_tenant_admin_context(
        db, mutation.actor, TenantAdminTarget(tenant_id, permission="can_manage_tenant_catalog")
    )
    tenant = ctx.tenant
    require_current_version(tenant.updated_at, version)
    values = dict(tenant.settings or {})
    before = values.get(SETTING)
    if org_ids is None:
        values.pop(SETTING, None)
    else:
        values[SETTING] = [
            str(org_id) for org_id in await require_company_orgs(db, tenant.id, org_ids)
        ]
    if values != tenant.settings:
        tenant.settings = values
        tenant.updated_at = bump_timestamp(tenant.updated_at)
        await audit_service.record_event(
            db,
            actor_type="user",
            actor_user_id=mutation.actor.id,
            actor_email_snapshot=mutation.actor.email,
            owner_user_id=mutation.actor.id,
            action=audit_actions.TENANT_CATALOG_UPDATE,
            target_type="tenant",
            target_id=tenant.id,
            target_name_snapshot=tenant.name,
            outcome="success",
            request=mutation.request,
            tenant_id=tenant.id,
            metadata={"key": SETTING, "before": before, "after": values.get(SETTING)},
        )
    view = await cache_setting(db, tenant)
    await db.commit()
    return view
