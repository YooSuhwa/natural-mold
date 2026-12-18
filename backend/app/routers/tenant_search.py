from uuid import UUID

from fastapi import APIRouter, Depends, Header, Request, Response
from sqlalchemy.ext.asyncio import AsyncSession

from app.authz import audit_actions
from app.authz.company_catalog import company_tier
from app.authz.policies import GOVERNANCE, authz_policy
from app.authz.runtime import get_authz
from app.authz.service import AuthzService
from app.dependencies import CurrentUser, get_current_user, get_db, verify_csrf
from app.exceptions import AppError
from app.models.organization import Tenant
from app.routers.tenant_policies import company_context
from app.schemas.search_settings import CompanySearch, Probe, ProbeResult, SearchView
from app.services.execution_contract.identity import ContractError
from app.services.search_credentials import SearchPolicyError, resolve_company_key, selection
from app.services.search_probe import run_probe
from app.services.tenants.catalog_common import (
    TenantCatalogMutation,
    lock_for_write,
    record,
    require_catalog_manager,
)
from app.services.tenants.versioning import (
    bump_timestamp,
    etag,
    require_current_version,
    utc_timestamp,
)
from app.tenancy.admin_context import TenantAdminContext

router = APIRouter(
    prefix="/api/tenants/{tenant_id}/search-settings/tavily", tags=["company administration"]
)


async def view(db: AsyncSession, response: Response, tenant: Tenant) -> SearchView:
    response.headers["ETag"] = etag(tenant.updated_at)
    config = None
    count = 0
    try:
        config = selection(tenant)
        reason = "disabled" if config else "not_configured"
        if config and config.credential_id:
            key = await resolve_company_key(db, tenant, config.credential_id, lock=False)
            count = len(company_tier(tenant).credential_orgs.get(key.id, ()))
            reason = None if count else "not_designated"
    except SearchPolicyError:
        reason = "unavailable"
    return SearchView(
        mode=config.mode if config else None,
        credential_id=config.credential_id if config else None,
        unit_price=config.unit_price if config else None,
        configured=reason is None,
        reason=reason,
        designated_org_count=count,
        updated_at=utc_timestamp(tenant.updated_at),
    )


@router.get("")
@authz_policy(GOVERNANCE)
async def get_company_search(
    response: Response,
    db: AsyncSession = Depends(get_db),
    context: TenantAdminContext = Depends(company_context),
) -> SearchView:
    require_catalog_manager(context)
    return await view(db, response, context.tenant)


def mutation(
    request: Request,
    db: AsyncSession = Depends(get_db),
    user: CurrentUser = Depends(get_current_user),
    _csrf: None = Depends(verify_csrf),
    _context: TenantAdminContext = Depends(company_context),
    authz: AuthzService = Depends(get_authz),
) -> TenantCatalogMutation:
    return TenantCatalogMutation(db, request, user, authz)


@router.put("")
@authz_policy(GOVERNANCE)
async def set_company_search(
    tenant_id: UUID,
    payload: CompanySearch,
    response: Response,
    if_match: str | None = Header(None, alias="If-Match"),
    change: TenantCatalogMutation = Depends(mutation),
) -> SearchView:
    tenant = (await lock_for_write(change, tenant_id)).tenant
    require_current_version(tenant.updated_at, if_match)
    if payload.credential_id:
        try:
            await resolve_company_key(change.db, tenant, payload.credential_id, lock=True)
        except SearchPolicyError:
            raise AppError(
                code="not_found",
                status=404,
                message="사용할 수 있는 회사 검색 키를 찾지 못했습니다.",
            ) from None
    tenant.settings = {
        **tenant.settings,
        "search_credentials": {"tavily": payload.model_dump(mode="json")},
    }
    tenant.updated_at = bump_timestamp(tenant.updated_at)
    await record(
        change,
        tenant,
        audit_actions.TENANT_SEARCH_SETTING_UPDATE,
        ("tenant", tenant.id, tenant.name),
        {"mode": payload.mode},
    )
    await change.db.flush()
    result = await view(change.db, response, tenant)
    await change.db.commit()
    return result


@router.post("/probe")
@authz_policy(GOVERNANCE)
async def probe_company_search(
    tenant_id: UUID,
    payload: Probe,
    idempotency_key: str = Header(
        alias="Idempotency-Key", min_length=1, max_length=160, pattern=r"^[!-~]+$"
    ),
    change: TenantCatalogMutation = Depends(mutation),
) -> ProbeResult:
    tenant = (await lock_for_write(change, tenant_id)).tenant
    try:
        return await run_probe(change, tenant, payload, idempotency_key)
    except (ContractError, SearchPolicyError):
        raise AppError(
            code="search_probe_unavailable",
            status=409,
            message="회사 검색 키와 단가, 검색 사용 설정을 확인해 주세요.",
        ) from None
