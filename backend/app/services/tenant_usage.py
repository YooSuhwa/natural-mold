"""Company usage by organization and a member's own remaining limit (plan 8.7, S26; H-06).

``tenant_usage`` reads ``daily_spend_user`` pinned to ``tenant_id`` (the billed caller's
organization rows), grouped per organization. ``my_usage_limit`` answers
``/api/me/usage-limits``: the caller's limit in the current organization, its use this
month and what is left under every higher limit — never the higher amounts themselves.
"""

from datetime import UTC, date, datetime, time, timedelta
from decimal import Decimal
from typing import Any
from uuid import UUID

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.authz.org_context import OrgContext
from app.authz.usage_limit_queries import billed_user_rows
from app.models.daily_spend_user import DailySpendUser
from app.models.organization import Organization
from app.models.token_usage import TokenUsage
from app.schemas.org_usage import UsageTotals
from app.schemas.usage_limits import (
    BillingMonthTotals,
    MemberPeriod,
    MyUsageLimit,
    TenantOrgUsage,
    TenantUsageSummary,
)
from app.tenancy.company_charges import accounting, company_cost
from app.tenancy.limit_balance import balance_of
from app.tenancy.limit_usage import (
    Subject,
    held_amount,
    load_tenant,
    period_of,
    subject_states,
)


def _sums() -> list[Any]:
    return [
        func.coalesce(func.sum(DailySpendUser.total_tokens_in), 0).label("tokens_in"),
        func.coalesce(func.sum(DailySpendUser.total_tokens_out), 0).label("tokens_out"),
        func.coalesce(func.sum(DailySpendUser.total_cost_usd), Decimal("0")).label("cost"),
        func.coalesce(func.sum(DailySpendUser.request_count), 0).label("requests"),
    ]


def _totals(row: Any) -> dict[str, Any]:
    return {
        "total_tokens_in": int(getattr(row, "tokens_in", 0)),
        "total_tokens_out": int(getattr(row, "tokens_out", 0)),
        "total_cost_usd": float(getattr(row, "cost", 0)),
        "request_count": int(getattr(row, "requests", 0)),
    }


async def tenant_usage(
    db: AsyncSession, tenant_id: UUID, from_date: date, to_date: date
) -> TenantUsageSummary:
    window = (
        DailySpendUser.tenant_id == tenant_id,
        DailySpendUser.date >= from_date,
        DailySpendUser.date <= to_date,
    )
    total = (await db.execute(select(*_sums()).where(*window))).one()
    by_org = {
        row.org_id: row
        for row in (
            await db.execute(
                select(DailySpendUser.org_id, *_sums())
                .where(*window)
                .group_by(DailySpendUser.org_id)
            )
        ).all()
    }
    company_keys = (
        await db.execute(
            select(
                func.coalesce(func.sum(TokenUsage.prompt_tokens), 0).label("tokens_in"),
                func.coalesce(func.sum(TokenUsage.completion_tokens), 0).label("tokens_out"),
                func.coalesce(func.sum(TokenUsage.estimated_cost), Decimal("0")).label("cost"),
                func.count(TokenUsage.id).label("requests"),
            ).where(
                TokenUsage.tenant_id == tenant_id,
                TokenUsage.llm_credential_scope == "tenant",
                TokenUsage.created_at >= datetime.combine(from_date, time.min),
                TokenUsage.created_at < datetime.combine(to_date + timedelta(days=1), time.min),
            )
        )
    ).one()
    orgs = (await db.scalars(select(Organization).where(Organization.tenant_id == tenant_id))).all()
    items = [
        TenantOrgUsage(
            org_id=org.id,
            name=org.name,
            monthly_spend_limit=org.monthly_spend_limit,
            **_totals(by_org.get(org.id)),
        )
        for org in orgs
    ]
    items.sort(key=lambda item: (-item.total_cost_usd, item.name, str(item.org_id)))
    exclusive = await company_cost(db, tenant_id, from_date, to_date + timedelta(days=1))
    totals, keys = _totals(total), _totals(company_keys)
    for summary in (totals, keys):
        summary["total_cost_usd"] += float(exclusive)
    return TenantUsageSummary(
        tenant_id=tenant_id,
        from_date=from_date,
        to_date=to_date,
        organizations=items,
        company_keys=UsageTotals(**keys),
        **totals,
    )


async def my_usage_limit(
    db: AsyncSession, context: OrgContext, *, now: datetime | None = None
) -> MyUsageLimit:
    moment = now or datetime.now(UTC)
    tenant = await load_tenant(db, context.tenant_id)
    settings = tenant.settings if tenant else None
    month = period_of(settings, moment)
    week = period_of(settings, moment, kind="week")
    subject = Subject(context.tenant_id, context.org_id, context.user_id)
    held = held_amount(context.tenant_id, "user", context.user_id, month, org_id=context.org_id)
    async with accounting(db):
        totals = (
            await db.execute(
                select(*_sums(), held.label("held")).where(
                    billed_user_rows(context.user_id, context),
                    DailySpendUser.date >= month.start,
                    DailySpendUser.date < month.end,
                )
            )
        ).one()
    states = await subject_states(
        db, subject, tenant, month, week, member_month_balance=(totals.cost, totals.held)
    )
    budget = balance_of(states)
    monthly = balance_of(tuple(s for s in states if s.period.kind == "month"))
    personal = [
        MemberPeriod(
            period=s.period.kind,
            source=s.source,
            limit=s.limit,
            used=s.used,
            held=s.held,
            remaining=s.remaining,
            starts_at=s.period.starts_at,
            resets_at=s.period.resets_at,
        )
        for s in states
        if s.source is not None and s.limit is not None and s.remaining is not None
    ]
    return MyUsageLimit(
        org_id=context.org_id,
        resets_at=month.resets_at,
        limit=next((p.limit for p in personal if p.period == "month"), None),
        used=totals.cost,
        remaining=monthly.amount,
        blocked=bool(monthly.blocked),
        blocked_scope=monthly.blocked[0].scope if monthly.blocked else None,
        periods=personal,
        available_amount=budget.amount,
        available_reason=budget.reason,
        is_blocked=bool(budget.blocked),
        blocking_reasons=list(budget.reasons),
        recovery=budget.recovery,
        retry_at=budget.retry_at,
        month_totals=BillingMonthTotals(
            starts_at=month.starts_at,
            resets_at=month.resets_at,
            cost_usd=totals.cost,
            total_tokens=totals.tokens_in + totals.tokens_out,
            request_count=totals.requests,
        ),
    )
