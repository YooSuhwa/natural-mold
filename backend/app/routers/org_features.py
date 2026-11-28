"""Organization administrators turn registered features on or off for their organization."""

from fastapi import APIRouter, Depends, Response
from sqlalchemy.ext.asyncio import AsyncSession

from app.authz.org_control import OrgControlContext
from app.authz.policies import GOVERNANCE, SELF, authz_policy
from app.dependencies import get_db, verify_csrf
from app.routers.org_retention import retention_policy_context
from app.routers.orgs import mutation_request, org_read_context
from app.schemas.feature_settings import FeatureSettingsView, FeatureUpdate
from app.services.feature_settings_admin import organization_features, update_organization_feature
from app.services.orgs.info import OrgMutationRequest
from app.services.orgs.versioning import etag

router = APIRouter(prefix="/api/orgs/{org_id}/features", tags=["organization administration"])


@router.get("", response_model=FeatureSettingsView)
@authz_policy(SELF)
async def get_organization_features(
    response: Response,
    db: AsyncSession = Depends(get_db),
    context: OrgControlContext = Depends(org_read_context),
) -> FeatureSettingsView:
    view = await organization_features(db, context.organization)
    response.headers["ETag"] = etag(view.updated_at)
    return view


@router.put("/{key}", response_model=FeatureSettingsView)
@authz_policy(GOVERNANCE)
async def put_organization_feature(
    key: str,
    payload: FeatureUpdate,
    response: Response,
    _csrf: None = Depends(verify_csrf),
    context: OrgControlContext = Depends(retention_policy_context),
    mutation: OrgMutationRequest = Depends(mutation_request),
) -> FeatureSettingsView:
    view = await update_organization_feature(mutation, context, key, payload.value)
    response.headers["ETag"] = etag(view.updated_at)
    return view
