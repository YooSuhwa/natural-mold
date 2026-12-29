"""``GET /api/orgs/{org_id}/usage[/members|/agents]`` (plan 9.6 ``can_view_usage``, S26; H-03).

Organization admins/auditors and company admins/auditors. Non-members get 404, members
without the permission 403 ``permission_required``. The window defaults to the last 30
days and is clamped to 365 (same as ``/api/usage/daily``).
"""

from datetime import date
from uuid import UUID

from fastapi import APIRouter, Depends, Query
from sqlalchemy.ext.asyncio import AsyncSession

from app.authz.org_context import OrgContext
from app.authz.org_oversight import load_org_oversight
from app.authz.policies import SELF, authz_policy
from app.database import bind_tenant
from app.dependencies import CurrentUser, get_current_user, get_db
from app.schemas.org_usage import (
    OrgAgentUsagePage,
    OrgApprovalsPage,
    OrgAttempt,
    OrgAttemptsPage,
    OrgCallsPage,
    OrgCallUsage,
    OrgMemberUsagePage,
    OrgToolsPage,
    OrgUsageSummary,
)
from app.services import gateway_activity, org_usage
from app.services.usage_aggregate import resolve_window

router = APIRouter(prefix="/api/orgs/{org_id}/usage", tags=["organization administration"])


async def usage_org(
    org_id: UUID,
    user: CurrentUser = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> UUID:
    """The checked organization's id; the session is bound to its company."""
    organization = await load_org_oversight(db, user, org_id, "can_view_usage")
    await bind_tenant(
        db, OrgContext(org_id=organization.id, tenant_id=organization.tenant_id, user_id=user.id)
    )
    return organization.id


def usage_window(
    from_: date | None = Query(None, alias="from", description="Inclusive start date."),
    to: date | None = Query(None, description="Inclusive end date (default: today)."),
) -> tuple[date, date]:
    return resolve_window(from_, to)


@router.get("", response_model=OrgUsageSummary)
@authz_policy(SELF)
async def get_org_usage(
    checked_org: UUID = Depends(usage_org),
    window: tuple[date, date] = Depends(usage_window),
    db: AsyncSession = Depends(get_db),
) -> OrgUsageSummary:
    totals = await org_usage.org_totals(db, checked_org, *window)
    return OrgUsageSummary(
        org_id=checked_org, from_date=window[0], to_date=window[1], **totals.model_dump()
    )


@router.get("/members", response_model=OrgMemberUsagePage)
@authz_policy(SELF)
async def get_org_usage_by_member(
    checked_org: UUID = Depends(usage_org),
    window: tuple[date, date] = Depends(usage_window),
    db: AsyncSession = Depends(get_db),
) -> OrgMemberUsagePage:
    items = await org_usage.org_usage_by_member(db, checked_org, *window)
    return OrgMemberUsagePage(
        org_id=checked_org, from_date=window[0], to_date=window[1], items=items
    )


@router.get("/agents", response_model=OrgAgentUsagePage)
@authz_policy(SELF)
async def get_org_usage_by_agent(
    checked_org: UUID = Depends(usage_org),
    window: tuple[date, date] = Depends(usage_window),
    db: AsyncSession = Depends(get_db),
) -> OrgAgentUsagePage:
    items = await org_usage.org_usage_by_agent(db, checked_org, *window)
    return OrgAgentUsagePage(
        org_id=checked_org, from_date=window[0], to_date=window[1], items=items
    )


@router.get("/calls", response_model=OrgCallsPage)
@authz_policy(SELF)
async def get_org_calls(
    group_by: gateway_activity.GroupBy = Query("purpose"),
    checked_org: UUID = Depends(usage_org),
    window: tuple[date, date] = Depends(usage_window),
    db: AsyncSession = Depends(get_db),
) -> OrgCallsPage:
    groups = await gateway_activity.call_groups(db, checked_org, *window, group_by)
    totals = await org_usage.org_totals(db, checked_org, *window)
    return OrgCallsPage(
        total_cost_usd=totals.total_cost_usd,
        items=[
            OrgCallUsage(
                key=group.key,
                calls=group.calls,
                sends=group.sends,
                failed=group.failed_sends,
                cost_usd=float(group.cost_usd),
                unknown_cost_calls=group.unknown_cost_calls,
                cache_read_tokens=group.tokens_cached,
                p50_ms=group.latency_p50_ms,
                p95_ms=group.latency_p95_ms,
            )
            for group in groups
        ],
    )


@router.get("/attempts", response_model=OrgAttemptsPage)
@authz_policy(SELF)
async def get_org_attempts(
    cursor: str | None = Query(None, max_length=100),
    limit: int = Query(50, ge=1, le=gateway_activity.MAX_ROWS),
    error_kind: str | None = Query(None, min_length=1, max_length=64),
    checked_org: UUID = Depends(usage_org),
    window: tuple[date, date] = Depends(usage_window),
    db: AsyncSession = Depends(get_db),
) -> OrgAttemptsPage:
    page = await gateway_activity.attempt_page(
        db, checked_org, *window, cursor=cursor, limit=limit, error_kind=error_kind
    )
    return OrgAttemptsPage(
        next_cursor=page.next_cursor,
        items=[
            OrgAttempt(
                run_id=row.run_id,
                purpose=row.purpose,
                model=row.model,
                transport=row.transport,
                status=row.outcome or "running",
                error_kind=row.error_kind,
                http_status=row.http_status,
                provider_request_id=row.provider_request_id,
                first_token_ms=row.first_token_ms,
                cost_source=row.cost_source,
            )
            for row in page.items
        ],
    )


@router.get("/tools", response_model=OrgToolsPage)
@authz_policy(SELF)
async def get_org_tools(
    checked_org: UUID = Depends(usage_org),
    window: tuple[date, date] = Depends(usage_window),
    db: AsyncSession = Depends(get_db),
) -> OrgToolsPage:
    return OrgToolsPage(items=await gateway_activity.tool_groups(db, checked_org, *window))


@router.get("/approvals", response_model=OrgApprovalsPage)
@authz_policy(SELF)
async def get_org_approvals(
    checked_org: UUID = Depends(usage_org),
    window: tuple[date, date] = Depends(usage_window),
    db: AsyncSession = Depends(get_db),
) -> OrgApprovalsPage:
    return OrgApprovalsPage(items=await gateway_activity.approval_groups(db, checked_org, *window))
