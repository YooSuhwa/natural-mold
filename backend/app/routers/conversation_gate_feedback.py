"""Personal gate feedback and a count-only view for company administrators."""

from uuid import UUID

from fastapi import APIRouter, Depends, Header, Response
from sqlalchemy.ext.asyncio import AsyncSession

from app.authz.org_context import OrgContext
from app.authz.policies import PRIVATE, SELF, authz_policy
from app.database import bind_tenant
from app.dependencies import (
    CurrentUser,
    get_current_user,
    get_db,
    get_org_context,
    owned_conversation,
    verify_csrf,
)
from app.schemas.conversation_gate import (
    GateFeedbackRequest,
    GateObservationSummary,
    GateReviewItems,
)
from app.services import conversation_gate_feedback as feedback
from app.services.tenants.versioning import etag
from app.tenancy.context import resolve_tenant_context
from app.tenancy.permissions import require_tenant_permission

router = APIRouter(tags=["conversation-gate"])


@router.get(
    "/api/conversations/{conversation_id}/gate-feedback", dependencies=[Depends(owned_conversation)]
)
@authz_policy(PRIVATE("conversations", param="conversation_id"))
async def list_gate_reviews(
    conversation_id: UUID,
    response: Response,
    db: AsyncSession = Depends(get_db),
    context: OrgContext = Depends(get_org_context),
) -> GateReviewItems:
    response.headers["Cache-Control"] = "private, no-store"
    return await feedback.review_items(db, context, conversation_id)


@router.post(
    "/api/conversations/{conversation_id}/gate-feedback",
    status_code=204,
    dependencies=[Depends(verify_csrf), Depends(owned_conversation)],
)
@authz_policy(PRIVATE("conversations", param="conversation_id"))
async def submit_gate_feedback(
    conversation_id: UUID,
    payload: GateFeedbackRequest,
    if_match: str | None = Header(default=None, alias="If-Match"),
    db: AsyncSession = Depends(get_db),
    context: OrgContext = Depends(get_org_context),
) -> Response:
    version = await feedback.submit_feedback(db, context, conversation_id, payload, if_match)
    return Response(
        status_code=204, headers={"Cache-Control": "private, no-store", "ETag": etag(version)}
    )


@router.get("/api/tenants/{tenant_id}/conversation-gate/summary")
@authz_policy(SELF)
async def get_gate_summary(
    tenant_id: UUID,
    response: Response,
    db: AsyncSession = Depends(get_db),
    user: CurrentUser = Depends(get_current_user),
) -> GateObservationSummary:
    company = await resolve_tenant_context(db, user, tenant_id)
    require_tenant_permission(company, "can_manage_tenant")
    await bind_tenant(db, company)
    response.headers["Cache-Control"] = "private, no-store"
    return await feedback.company_summary(db, company.tenant_id)
