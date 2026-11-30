"""Company administrators turn registered features on or off for the company."""

from fastapi import APIRouter, Depends, Header, Request, Response
from sqlalchemy.ext.asyncio import AsyncSession

from app.authz.policies import GOVERNANCE, SELF, authz_policy
from app.dependencies import CurrentUser, get_current_user, get_db, verify_csrf
from app.routers.tenant_policies import company_context
from app.schemas.feature_settings import FeatureSettingsView, FeatureUpdate
from app.services.feature_settings_admin import company_features, update_company_feature
from app.services.tenants.policies import TenantPolicyMutation
from app.services.tenants.versioning import etag
from app.tenancy.admin_context import TenantAdminContext

router = APIRouter(prefix="/api/tenants/{tenant_id}/features", tags=["company administration"])


@router.get("", response_model=FeatureSettingsView)
@authz_policy(SELF)
async def get_company_features(
    response: Response,
    db: AsyncSession = Depends(get_db),
    context: TenantAdminContext = Depends(company_context),
) -> FeatureSettingsView:
    view = await company_features(db, context.tenant)
    response.headers["ETag"] = etag(view.updated_at)
    return view


@router.put("/{key}", response_model=FeatureSettingsView)
@authz_policy(GOVERNANCE)
async def put_company_feature(
    key: str,
    payload: FeatureUpdate,
    request: Request,
    response: Response,
    db: AsyncSession = Depends(get_db),
    user: CurrentUser = Depends(get_current_user),
    _csrf: None = Depends(verify_csrf),
    context: TenantAdminContext = Depends(company_context),
    if_match: str | None = Header(default=None, alias="If-Match"),
) -> FeatureSettingsView:
    mutation = TenantPolicyMutation(db=db, request=request, expected_version=if_match, actor=user)
    view = await update_company_feature(mutation, context, key, payload.value)
    response.headers["ETag"] = etag(view.updated_at)
    return view
