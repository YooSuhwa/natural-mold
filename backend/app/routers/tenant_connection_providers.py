from uuid import UUID

from fastapi import APIRouter, Depends, Header, Request, Response
from sqlalchemy.ext.asyncio import AsyncSession

from app.authz import audit_actions
from app.authz.policies import GOVERNANCE, authz_policy
from app.authz.runtime import get_authz
from app.authz.service import AuthzService
from app.config import settings
from app.connections.contracts import ConnectionProvider
from app.connections.registry import external_providers, get_provider
from app.connections.service import enabled_in, require_profiles
from app.dependencies import CurrentUser, get_current_user, get_db, verify_csrf
from app.exceptions import ValidationError
from app.routers.tenant_policies import company_context
from app.schemas.connection import ProviderList, ProviderSetting, ProviderView
from app.services.tenants.catalog_common import (
    TenantCatalogMutation,
    lock_for_write,
    record,
    require_catalog_manager,
)
from app.services.tenants.versioning import bump_timestamp, etag, require_current_version
from app.tenancy.admin_context import TenantAdminContext

router = APIRouter(
    prefix="/api/tenants/{tenant_id}/connection-providers", tags=["company administration"]
)


def _item(provider: ConnectionProvider, enabled: bool) -> ProviderView:
    return ProviderView(
        provider_key=provider.key,
        name=provider.name,
        kind=provider.kind,
        token_storage=provider.token_storage,
        docs_url=provider.docs_url,
        enabled=enabled,
    )


@router.get("")
@authz_policy(GOVERNANCE)
async def connection_providers(
    response: Response,
    context: TenantAdminContext = Depends(company_context),
) -> ProviderList:
    require_catalog_manager(context)
    tenant = context.tenant
    response.headers["ETag"] = etag(tenant.updated_at)
    providers = external_providers() if settings.connection_profiles_enabled else ()
    return ProviderList(
        items=[_item(provider, enabled_in(tenant.settings, provider.key)) for provider in providers]
    )


@router.put("/{provider_key}")
@authz_policy(GOVERNANCE)
async def update_connection_provider(
    tenant_id: UUID,
    provider_key: str,
    payload: ProviderSetting,
    request: Request,
    response: Response,
    db: AsyncSession = Depends(get_db),
    context: TenantAdminContext = Depends(company_context),
    user: CurrentUser = Depends(get_current_user),
    authz: AuthzService = Depends(get_authz),
    _csrf: None = Depends(verify_csrf),
    if_match: str | None = Header(default=None, alias="If-Match"),
) -> ProviderView:
    require_catalog_manager(context)
    require_profiles()
    mutation = TenantCatalogMutation(db, request, user, authz)
    tenant = (await lock_for_write(mutation, tenant_id)).tenant
    if provider_key == "moldy":
        raise ValidationError(
            "connection_provider_required", "몰디 자체 연결은 항상 켜져 있습니다."
        )
    require_current_version(tenant.updated_at, if_match)
    provider = get_provider(provider_key)
    policy = tenant.settings or {}
    previous = enabled_in(policy, provider_key)
    if previous != payload.enabled:
        selected = policy.get("connection_providers")
        providers = selected if isinstance(selected, dict) else {}
        tenant.settings = {
            **policy,
            "connection_providers": {**providers, provider_key: payload.enabled},
        }
        tenant.updated_at = bump_timestamp(tenant.updated_at)
        await record(
            mutation,
            tenant,
            audit_actions.TENANT_CONNECTION_PROVIDER_UPDATE,
            ("tenant", tenant.id, tenant.name),
            {"provider_key": provider_key, "before": previous, "after": payload.enabled},
        )
        await db.flush()
    response.headers["ETag"] = etag(tenant.updated_at)
    await db.commit()
    return _item(provider, payload.enabled)
