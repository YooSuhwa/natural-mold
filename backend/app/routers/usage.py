from __future__ import annotations

import uuid
from datetime import date as date_type
from typing import Any, Literal, TypedDict

from fastapi import APIRouter, Depends, Query
from sqlalchemy.ext.asyncio import AsyncSession

from app.authz.agent_usage_access import agent_usage_gate
from app.authz.org_context import OrgContext
from app.authz.policies import RES, SELF, authz_policy
from app.authz.room_access import authorize_room
from app.authz.runtime import get_authz
from app.authz.service import AuthzService
from app.dependencies import get_db, get_org_context, get_tenant_context
from app.schemas.token_usage import RoomUsageResponse
from app.services import usage_aggregate, usage_service
from app.services.room_usage import room_spend
from app.tenancy.context import TenantContext

router = APIRouter(prefix="/api", tags=["usage"])


@router.get("/rooms/{room_id}/usage")
@authz_policy(RES("room", "can_view", param="room_id", min_visible="can_view"))
async def get_room_usage(
    room_id: uuid.UUID,
    db: AsyncSession = Depends(get_db),
    context: OrgContext = Depends(get_org_context),
    authz: AuthzService = Depends(get_authz),
) -> RoomUsageResponse:
    """Aggregate the authenticated viewer's bills for this room."""
    room = await authorize_room(db, context, room_id, authz=authz)
    spend = await room_spend(db, room_id=room.id, viewer=context)
    return RoomUsageResponse.model_validate(spend, from_attributes=True)


@router.get("/agents/{agent_id}/usage")
@authz_policy(RES("agent", "can_view_config", param="agent_id", min_visible="can_run"))
async def get_agent_usage(
    agent_id: uuid.UUID,
    period: usage_service.UsagePeriod | None = None,
    db: AsyncSession = Depends(get_db),
    own_usage_of: uuid.UUID | None = Depends(agent_usage_gate),
):
    return await usage_service.get_agent_usage(db, agent_id, period, caller_user_id=own_usage_of)


@router.get("/usage/summary")
@authz_policy(SELF)
async def get_usage_summary(
    period: usage_service.UsagePeriod | None = None,
    db: AsyncSession = Depends(get_db),
    company: TenantContext = Depends(get_tenant_context),
):
    return await usage_service.get_usage_summary(db, company.user_id, period, context=company)


class DailyFilters(TypedDict):
    target_kind: Literal["user", "agent", "model"]
    target_id: uuid.UUID | None
    from_date: date_type | None
    to_date: date_type | None
    group_by: Literal["date", "target"]


def daily_filters(
    target_kind: Literal["user", "agent", "model"] = Query(..., description="Aggregate axis."),
    target_id: uuid.UUID | None = Query(
        None, description="Optional single target id; omit for all targets."
    ),
    from_: date_type | None = Query(
        None, alias="from", description="Inclusive start date (default: today - 30d)."
    ),
    to: date_type | None = Query(None, description="Inclusive end date (default: today)."),
    group_by: Literal["date", "target"] = Query(
        "date",
        description=(
            "``date`` returns one row per day. ``target`` returns one row per "
            "(date, target_id) pair so the dashboard can render multi-series."
        ),
    ),
) -> DailyFilters:
    return DailyFilters(
        target_kind=target_kind, target_id=target_id, from_date=from_, to_date=to, group_by=group_by
    )


@router.get("/usage/daily")
@authz_policy(SELF)
async def get_daily_spend(
    filters: DailyFilters = Depends(daily_filters),
    db: AsyncSession = Depends(get_db),
    company: TenantContext = Depends(get_tenant_context),
) -> list[dict[str, Any]]:
    """Daily spend aggregates for the current user across organizations."""
    return await usage_aggregate.get_daily_spend(
        db, user_id=company.user_id, context=company, **filters
    )


@router.get("/me/usage/daily")
@authz_policy(SELF)
async def get_my_daily_spend(
    filters: DailyFilters = Depends(daily_filters),
    db: AsyncSession = Depends(get_db),
    context: OrgContext = Depends(get_org_context),
) -> list[dict[str, Any]]:
    """History and CSV rows billed to the caller in the active organization."""
    return await usage_aggregate.get_daily_spend(
        db, user_id=context.user_id, context=context, **filters
    )
