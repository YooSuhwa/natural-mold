from __future__ import annotations

import uuid
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from typing import Literal

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.authz.usage_limit_queries import billed_user_rows
from app.services.usage_caller_breakdown import agent_calls, own_usage_by_agent
from app.tenancy.context import TenantContext

UsagePeriod = Literal["7d", "30d", "90d", "week", "month", "all"]


def _bounds(period: UsagePeriod | None) -> tuple[date, date] | tuple[None, None]:
    if period is None or period == "all":
        return None, None
    days = {"7d": 7, "30d": 30, "90d": 90, "week": 7, "month": 30}[period]
    today = datetime.now(UTC).date()
    return today - timedelta(days=days - 1), today


async def get_agent_usage(
    db: AsyncSession,
    agent_id: uuid.UUID,
    period: UsagePeriod | None = None,
    *,
    caller_user_id: uuid.UUID | None = None,
) -> dict:
    """``caller_user_id`` set: only that caller's usage (a runner's own, F-14)."""
    start, end = _bounds(period)
    calls = agent_calls(agent_id, caller_user_id, from_date=start, to_date=end).c
    query = select(
        func.coalesce(func.sum(calls.tokens_in), 0).label("prompt_tokens"),
        func.coalesce(func.sum(calls.tokens_out), 0).label("completion_tokens"),
        func.coalesce(func.sum(calls.tokens_in + calls.tokens_out), 0).label("total_tokens"),
        func.coalesce(func.sum(calls.cost_usd), Decimal("0")).label("estimated_cost"),
    )

    result = await db.execute(query)
    row = result.one()

    return {
        "agent_id": str(agent_id),
        "period": period or "all",
        "prompt_tokens": row.prompt_tokens,
        "completion_tokens": row.completion_tokens,
        "total_tokens": row.total_tokens,
        "estimated_cost_usd": float(row.estimated_cost),
    }


async def get_usage_summary(
    db: AsyncSession,
    user_id: uuid.UUID,
    period: UsagePeriod | None = None,
    *,
    context: TenantContext | None = None,
) -> dict:
    from app.models.daily_spend_user import DailySpendUser

    spend_query = select(
        func.coalesce(func.sum(DailySpendUser.total_tokens_in), 0).label("prompt_tokens"),
        func.coalesce(func.sum(DailySpendUser.total_tokens_out), 0).label("completion_tokens"),
        func.coalesce(
            func.sum(DailySpendUser.total_tokens_in + DailySpendUser.total_tokens_out),
            0,
        ).label("total_tokens"),
        func.coalesce(func.sum(DailySpendUser.total_cost_usd), Decimal("0")).label(
            "estimated_cost"
        ),
    ).where(billed_user_rows(user_id, context))
    start, end = _bounds(period)
    if start is not None and end is not None:
        spend_query = spend_query.where(DailySpendUser.date.between(start, end))
    spend_result = await db.execute(spend_query)
    totals = spend_result.one()

    by_agent = await own_usage_by_agent(db, user_id, context=context, from_date=start, to_date=end)

    return {
        "period": period or "all",
        "prompt_tokens": totals.prompt_tokens,
        "completion_tokens": totals.completion_tokens,
        "total_tokens": totals.total_tokens,
        "estimated_cost_usd": float(totals.estimated_cost),
        "by_agent": by_agent,
    }
