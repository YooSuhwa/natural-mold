from collections import defaultdict
from dataclasses import dataclass
from datetime import UTC, datetime, time, timedelta
from decimal import Decimal

from sqlalchemy import and_, case, func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.authz.analytics import Access
from app.models.conversation_run import ConversationRun as Run
from app.models.daily_spend_user import DailySpendUser as Daily
from app.models.execution_contract import CompanyCharge
from app.models.organization import Organization
from app.models.spend_event import SpendEvent as Receipt
from app.models.token_usage import TokenUsage as Usage
from app.services.analytics.metrics import web_runs
from app.services.analytics.window import Window, utc_naive
from app.tenancy.company_charges import accounting, company_cost
from app.tenancy.limit_usage import decimal_limit, period_of, spend_used


class Charges:
    def __init__(self):
        self.amount = Decimal(0)
        self.tokens = 0
        self.sample = self.pending = self.missing = self.legacy = self.adjustments = 0
        self.daily = defaultdict(Decimal)
        self.previous_daily = defaultdict(Decimal)

    def add(self, day, price, tokens, legacy):
        self.tokens += tokens
        self.legacy += int(legacy)
        if price is None:
            self.missing += 1
        else:
            self.sample += 1
            self.amount += price
            self.daily[day] += price
            self.adjustments += int(price < 0)

    def result(self):
        status = "ready"
        if self.missing or self.pending:
            status = "partial" if self.sample else "pending" if self.pending else "not_collected"
        elif not self.sample:
            status = "unsupported"
        return {
            "status": status,
            "amount": str(self.amount) if self.sample else None,
            "tokens": self.tokens,
            "currency": "USD",
            "day_basis": "UTC",
            "sample_count": self.sample,
            "missing_count": self.missing,
            "pending": self.pending,
            "legacy": self.legacy,
            "adjustments": self.adjustments,
            "previous_daily": {str(k): str(v) for k, v in self.previous_daily.items()},
            "daily": {str(k): str(v) for k, v in self.daily.items()},
        }


def receipt_price():
    """Use the receipt's price source, falling back to run totals for legacy receipts."""
    legacy_unknown = and_(
        Receipt.cost_source.is_(None),
        Usage.run_id.is_not(None),
        Usage.estimated_cost.is_(None),
    )
    unknown = and_(
        Receipt.cost_usd == 0,
        or_(Receipt.cost_source == "unknown", legacy_unknown),
    )
    return case((unknown, None), else_=Receipt.cost_usd)


async def charges(db: AsyncSession, access: Access, w: Window):
    """A linked usage is a summary, even when its receipts fall outside the window."""
    start, end = w.start.date(), w.end.date()
    first = start - w.shift if access.agent_id else start
    stmt = (
        web_runs(access)
        .join(
            Usage,
            and_(
                Usage.run_id == Run.id,
                Usage.tenant_id == Run.tenant_id,
                Usage.org_id == Run.org_id,
                Usage.agent_id == Run.agent_id,
                Usage.conversation_id == Run.conversation_id,
            ),
        )
        .outerjoin(
            Receipt, and_(Receipt.usage_id == Usage.id, Receipt.tenant_id == Usage.tenant_id)
        )
        .where(
            Usage.room_id.is_(None),
            Usage.auxiliary_run_id.is_(None),
            Run.started_at < utc_naive(w.end),
            or_(
                Receipt.spent_on.between(first, end),
                and_(
                    Receipt.settled_at.is_(None),
                    Usage.created_at >= datetime.combine(first, time.min),
                    Usage.created_at < datetime.combine(end + timedelta(days=1), time.min),
                ),
            ),
        )
        .add_columns(
            Usage.agent_id,
            Usage.created_at,
            Usage.estimated_cost,
            Usage.total_tokens,
            Receipt.event_id,
            Receipt.spent_on,
            Receipt.settled_at,
            receipt_price().label("cost_usd"),
            Receipt.tokens_in,
            Receipt.tokens_out,
        )
        .where(
            or_(
                Receipt.settled_at.is_(None),
                and_(Receipt.org_id == Usage.org_id, Receipt.agent_id == Usage.agent_id),
            )
        )
    )
    if access.caller:
        stmt = stmt.where(access.personal_charges())
    groups = defaultdict(Charges)
    for row in await db.execute(stmt):
        group = groups[row.agent_id]
        day = row.created_at.date() if row.event_id is None else row.spent_on
        if row.event_id is not None and row.settled_at is None:
            if row.created_at.date() >= start:
                group.pending += 1
        elif day is not None and day < start:
            price = row.estimated_cost if row.event_id is None else row.cost_usd
            if price is not None:
                group.previous_daily[day] += price
        elif row.event_id is None:
            group.add(row.created_at.date(), row.estimated_cost, row.total_tokens, True)
        elif row.spent_on is None:
            group.pending += 1
        else:
            group.add(
                row.spent_on, row.cost_usd, (row.tokens_in or 0) + (row.tokens_out or 0), False
            )
    return groups


def budget(limit, used, period):
    return {
        "limit": str(limit) if limit is not None else None,
        "used": str(used),
        "ratio": float(used / limit) if limit else None,
        "resets_at": period.resets_at,
        "exceeded": limit is not None and used >= limit,
        "period": period.key,
    }


@dataclass
class Evidence:
    pending: int = 0
    missing: int = 0
    priced: int = 0
    adjustments: int = 0

    def describe(self, amount: Decimal):
        partial = bool(self.missing or self.pending)
        return {
            "pending": self.pending,
            "missing_count": self.missing,
            "adjustments": self.adjustments,
            "status": "partial" if partial else "ready",
            "amount": None if partial and not self.priced and not amount else str(amount),
        }


async def coverage(db: AsyncSession, access: Access, start, end):
    """Count price evidence once per source without adding it to the daily ledger."""
    legacy = Receipt.event_id.is_(None)
    usage = (
        select(
            Usage.org_id,
            func.count(Receipt.event_id).filter(Receipt.settled_at.is_(None)),
            func.count().filter(legacy, Usage.estimated_cost.is_(None)),
            func.count(Usage.estimated_cost).filter(legacy),
        )
        .outerjoin(
            Receipt, and_(Receipt.tenant_id == Usage.tenant_id, Receipt.usage_id == Usage.id)
        )
        .where(
            Usage.tenant_id == access.tenant.id,
            Usage.created_at >= datetime.combine(start, time.min),
            Usage.created_at < datetime.combine(end, time.min),
        )
        .group_by(Usage.org_id)
    )
    price = receipt_price()
    receipts = (
        select(
            Receipt.org_id,
            func.count().filter(price.is_(None)),
            func.count(price),
            func.count().filter(Receipt.cost_usd < 0),
        )
        .select_from(Receipt)
        .outerjoin(
            Usage,
            and_(
                Usage.id == Receipt.usage_id,
                Usage.tenant_id == Receipt.tenant_id,
                Usage.org_id == Receipt.org_id,
            ),
        )
        .where(
            Receipt.tenant_id == access.tenant.id,
            Receipt.spent_on >= start,
            Receipt.spent_on < end,
            Receipt.settled_at.is_not(None),
        )
        .group_by(Receipt.org_id)
    )
    if access.org_id:
        usage = usage.where(Usage.org_id == access.org_id)
        receipts = receipts.where(Receipt.org_id == access.org_id)
    groups = defaultdict(Evidence)
    for org, pending, missing, priced in await db.execute(usage):
        groups[org] = Evidence(pending, missing, priced)
    for org, missing, priced, adjustments in await db.execute(receipts):
        groups[org].missing += missing
        groups[org].priced += priced
        groups[org].adjustments += adjustments
    overall = Evidence()
    for item in groups.values():
        overall.pending += item.pending
        overall.missing += item.missing
        overall.priced += item.priced
        overall.adjustments += item.adjustments
    if access.kind == "tenant":
        async with accounting(db):
            priced, adjustments = (
                await db.execute(
                    select(func.count(), func.count().filter(CompanyCharge.direction < 0)).where(
                        CompanyCharge.tenant_id == access.tenant.id,
                        CompanyCharge.occurred_on >= start,
                        CompanyCharge.occurred_on < end,
                    )
                )
            ).one()
            overall.priced += priced
            overall.adjustments += adjustments
    return overall, groups


async def accounts(db: AsyncSession, access: Access, w: Window, orgs: list[Organization]):
    tenant = access.tenant
    month = period_of(tenant.settings, w.now)
    start, end = w.start.date(), w.end.date()
    filters = [Daily.tenant_id == tenant.id]
    if access.org_id:
        filters.append(Daily.org_id == access.org_id)

    async def totals(first, last):
        stmt = (
            select(Daily.org_id, func.sum(Daily.total_cost_usd))
            .where(*filters, Daily.date >= first, Daily.date < last)
            .group_by(Daily.org_id)
        )
        return dict((await db.execute(stmt)).tuples().all())

    exclusive = end + timedelta(days=1)
    by_org = await totals(start, exclusive)
    used = await totals(month.start, month.end)
    overall, evidence = await coverage(db, access, start, exclusive)
    rows = [
        {
            "id": o.id,
            "name": o.name,
            **evidence[o.id].describe(by_org.get(o.id, Decimal(0))),
            "budget": budget(o.monthly_spend_limit, used.get(o.id, Decimal(0)), month),
        }
        for o in orgs
    ]
    common = company = None
    if access.kind == "tenant":
        common = await company_cost(db, tenant.id, start, exclusive)
        company = budget(
            decimal_limit(tenant.limits.get("monthly_spend_limit")),
            await spend_used(db, "tenant", tenant.id, month),
            month,
        )
    assigned = sum(by_org.get(o.id, Decimal(0)) for o in orgs)
    total = sum(by_org.values(), Decimal(0))
    return {
        **overall.describe(total + (common or 0)),
        "company_only": str(common) if common is not None else None,
        "unassigned": str(total - assigned),
        "budget": company,
        "day_basis": "UTC",
        "currency": "USD",
        "provisional": end >= w.now.astimezone(UTC).date(),
    }, rows
