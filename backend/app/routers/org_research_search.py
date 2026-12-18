"""Organization administrators manage external research-search destinations and limits."""

from fastapi import APIRouter, Depends, Response
from sqlalchemy.ext.asyncio import AsyncSession

from app.authz.org_control import OrgControlContext
from app.authz.policies import GOVERNANCE, SELF, authz_policy
from app.dependencies import get_db, verify_csrf
from app.routers.org_catalog import org_policy_read_context
from app.routers.orgs import mutation_request
from app.schemas.execution_timezone import OrganizationTimezone, TimezoneChoice
from app.schemas.research_search import ResearchSearchPolicy, ResearchSearchPolicyView
from app.schemas.search_settings import Readiness, WebPolicy, WebView
from app.services.orgs.info import OrgMutationRequest
from app.services.orgs.research_search import (
    research_search_policy_view,
    update_research_search_policy,
    update_timezone,
    update_web,
    web_view,
)
from app.services.orgs.versioning import etag, utc_timestamp
from app.services.search_readiness import readiness

router = APIRouter(prefix="/api/orgs/{org_id}", tags=["organization administration"])


@router.get("/research-search-policy", response_model=ResearchSearchPolicyView)
@authz_policy(SELF)
async def get_research_search_policy(
    response: Response, context: OrgControlContext = Depends(org_policy_read_context)
) -> ResearchSearchPolicyView:
    view = research_search_policy_view(context.organization)
    response.headers["ETag"] = etag(view.updated_at)
    return view


@router.put(
    "/research-search-policy",
    response_model=ResearchSearchPolicyView,
    dependencies=[Depends(verify_csrf)],
)
@authz_policy(GOVERNANCE)
async def put_research_search_policy(
    payload: ResearchSearchPolicy,
    response: Response,
    context: OrgControlContext = Depends(org_policy_read_context),
    mutation: OrgMutationRequest = Depends(mutation_request),
) -> ResearchSearchPolicyView:
    view = await update_research_search_policy(mutation, context, payload)
    response.headers["ETag"] = etag(view.updated_at)
    return view


@router.get("/research-web-policy")
@authz_policy(SELF)
async def get_web_policy(
    response: Response, context: OrgControlContext = Depends(org_policy_read_context)
) -> WebView:
    view = web_view(context.organization)
    response.headers["ETag"] = etag(view.updated_at)
    return view


@router.put("/research-web-policy", dependencies=[Depends(verify_csrf)])
@authz_policy(GOVERNANCE)
async def put_web_policy(
    payload: WebPolicy,
    response: Response,
    context: OrgControlContext = Depends(org_policy_read_context),
    mutation: OrgMutationRequest = Depends(mutation_request),
) -> WebView:
    view = await update_web(mutation, context, payload)
    response.headers["ETag"] = etag(view.updated_at)
    return view


@router.get("/research-readiness")
@authz_policy(SELF)
async def get_readiness(
    context: OrgControlContext = Depends(org_policy_read_context),
    db: AsyncSession = Depends(get_db),
) -> Readiness:
    return await readiness(db, context.organization)


@router.get("/execution-timezone")
@authz_policy(SELF)
async def read_execution_timezone(
    response: Response, context: OrgControlContext = Depends(org_policy_read_context)
) -> OrganizationTimezone:
    org = context.organization
    response.headers["ETag"] = etag(org.updated_at)
    return OrganizationTimezone.model_validate(
        {
            "timezone": org.settings.get("default_timezone"),
            "updated_at": utc_timestamp(org.updated_at),
        }
    )


@router.put("/execution-timezone", dependencies=[Depends(verify_csrf)])
@authz_policy(GOVERNANCE)
async def set_execution_timezone(
    payload: TimezoneChoice,
    response: Response,
    context: OrgControlContext = Depends(org_policy_read_context),
    mutation: OrgMutationRequest = Depends(mutation_request),
) -> OrganizationTimezone:
    view = await update_timezone(mutation, context, payload)
    response.headers["ETag"] = etag(view.updated_at)
    return view
