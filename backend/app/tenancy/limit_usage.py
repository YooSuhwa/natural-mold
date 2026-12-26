"""Monthly spend of the four limit scopes (plan 8.7, D25, Q8; H-06).

Spend is read from the F-14 org-keyed daily aggregates: company and organization totals
and the per-organization user total come from ``daily_spend_user`` (the billed caller),
the agent total from ``daily_spend_agent``. The month starts on the 1st at 00:00 in the
company's time zone (``tenants.settings.timezone``, default Asia/Seoul). The aggregate
rows are whole UTC days, so a period is counted as the UTC days from the first UTC
midnight at or after the local month start up to the same point of the next month, and
``resets_at`` is exactly that next UTC midnight (Seoul: 09:00 KST on the 1st; New York:
the 2nd 00:00 UTC). Counted window and ``resets_at`` therefore always agree; the price is
a reset up to one day after local midnight (no partial boundary day is ever counted).

Stored limits (NULL = no limit, only the higher ones apply):

* company — ``tenants.limits.monthly_spend_limit`` (the B-12 key);
* organization — ``organizations.monthly_spend_limit``;
* user — ``organization_members.monthly_spend_limit`` of that organization, else the
  organization policy ``settings.default_member_limit``;
* agent — ``agents.monthly_spend_limit``.
"""

from collections.abc import Mapping
from dataclasses import dataclass
from datetime import UTC, date, datetime, time, timedelta
from decimal import Decimal, InvalidOperation
from typing import Final, Literal
from uuid import UUID
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.authz.usage_limit_queries import org_member
from app.models.agent import Agent
from app.models.daily_spend_agent import DailySpendAgent
from app.models.daily_spend_user import DailySpendUser
from app.models.organization import Organization, Tenant

Scope = Literal["tenant", "org", "user", "agent"]
SCOPES: Final[tuple[Scope, ...]] = ("tenant", "org", "user", "agent")
DEFAULT_TIMEZONE: Final = "Asia/Seoul"


@dataclass(frozen=True, slots=True)
class Subject:
    """Who a model call is booked to: the run's company, organization, caller and agent."""

    tenant_id: UUID
    org_id: UUID
    user_id: UUID
    agent_id: UUID | None = None


@dataclass(frozen=True, slots=True)
class Period:
    start: date
    end: date
    resets_at: datetime
    key: str
    kind: Literal["month", "week"] = "month"

    @property
    def starts_at(self) -> datetime:
        return datetime.combine(self.start, time.min, UTC)


@dataclass(frozen=True, slots=True)
class LimitState:
    scope: Scope
    scope_id: UUID
    limit: Decimal | None
    used: Decimal
    period: Period
    source: Literal["member", "org_default"] | None = None
    held: Decimal = Decimal(0)

    @property
    def spend_kind(self) -> Literal["weekly_spend", "monthly_spend"]:
        return "weekly_spend" if self.period.kind == "week" else "monthly_spend"

    @property
    def reason(self) -> Literal["week", "month", "shared", "agent"]:
        if self.scope == "user":
            return self.period.kind
        return "agent" if self.scope == "agent" else "shared"

    @property
    def exceeded(self) -> bool:
        return self.limit is not None and self.used >= self.limit

    @property
    def remaining(self) -> Decimal | None:
        return None if self.limit is None else max(self.limit - self.used - self.held, Decimal(0))


def company_timezone(tenant_settings: Mapping[str, object] | None) -> ZoneInfo:
    name = (tenant_settings or {}).get("timezone")
    try:
        return ZoneInfo(name if isinstance(name, str) and name else DEFAULT_TIMEZONE)
    except (ZoneInfoNotFoundError, ValueError):
        return ZoneInfo(DEFAULT_TIMEZONE)


def _first_of_next(first: date) -> date:
    return (first + timedelta(days=32)).replace(day=1)


def _boundary(first: date, zone: ZoneInfo) -> date:
    """The first UTC day counted for the local month starting on ``first``."""
    moment = datetime.combine(first, time.min, zone).astimezone(UTC)
    return moment.date() if moment.time() == time(0) else moment.date() + timedelta(days=1)


def period_of(
    tenant_settings: Mapping[str, object] | None,
    now: datetime | None = None,
    *,
    kind: Literal["month", "week"] = "month",
) -> Period:
    zone = company_timezone(tenant_settings)
    moment = now or datetime.now(UTC)
    local = moment.astimezone(zone).date()
    utc_day = moment.astimezone(UTC).date()
    if kind == "week":
        first = local - timedelta(days=local.weekday())
        if utc_day < _boundary(first, zone):
            first -= timedelta(weeks=1)
        following = first + timedelta(weeks=1)
        key = first.isoformat()
    else:
        first = local.replace(day=1)
        if utc_day < _boundary(first, zone):
            first = (first - timedelta(days=1)).replace(day=1)
        following = _first_of_next(first)
        key = f"{first:%Y-%m}"
    start, end = _boundary(first, zone), _boundary(following, zone)
    return Period(start, end, datetime.combine(end, time.min, UTC), key, kind)


def decimal_limit(value: object) -> Decimal | None:
    """A stored JSON limit (number or numeric string) as a Decimal; anything else = none."""
    if value is None or isinstance(value, bool):
        return None
    try:
        number = Decimal(str(value))
    except (InvalidOperation, ValueError):
        return None
    return number if number.is_finite() and number >= 0 else None


def int_limit(value: object) -> int | None:
    if isinstance(value, bool) or not isinstance(value, int | float | str):
        return None
    try:
        number = int(value)
    except ValueError:
        return None
    return number if number >= 0 else None


def daily_cost(scope: Scope, scope_id: UUID, period: Period, *, org_id: UUID | None = None):
    if scope == "agent":
        query = select(func.coalesce(func.sum(DailySpendAgent.total_cost_usd), 0)).where(
            DailySpendAgent.agent_id == scope_id,
            DailySpendAgent.date >= period.start,
            DailySpendAgent.date < period.end,
        )
    else:
        column = {
            "tenant": DailySpendUser.tenant_id,
            "org": DailySpendUser.org_id,
            "user": DailySpendUser.user_id,
        }[scope]
        query = select(func.coalesce(func.sum(DailySpendUser.total_cost_usd), 0)).where(
            column == scope_id,
            DailySpendUser.date >= period.start,
            DailySpendUser.date < period.end,
        )
        if scope == "user":
            query = query.where(DailySpendUser.org_id == org_id)
    return query.scalar_subquery()


def held_amount(
    tenant_id: UUID, scope: Scope, scope_id: UUID, period: Period, *, org_id: UUID | None
):
    from app.models.execution_contract import BudgetPeriod
    from app.services.execution_contract.periods import subject_key

    held = select(BudgetPeriod.held).filter_by(
        tenant_id=tenant_id,
        axis=scope,
        subject_key=subject_key(org_id, scope, scope_id),
        period_kind=period.kind,
        period_start=period.starts_at,
        currency="USD",
    )
    return func.coalesce(held.scalar_subquery(), Decimal(0))


async def spend_balance(
    db: AsyncSession,
    tenant_id: UUID,
    scope: Scope,
    scope_id: UUID,
    period: Period,
    *,
    org_id: UUID | None,
) -> tuple[Decimal, Decimal]:
    from app.tenancy.company_charges import accounting, company_sum

    posted = daily_cost(scope, scope_id, period, org_id=org_id)
    if scope == "tenant":
        posted = posted + company_sum(tenant_id, period.start, period.end)
    held = held_amount(tenant_id, scope, scope_id, period, org_id=org_id)
    async with accounting(db):
        used, reserved = (await db.execute(select(posted, held))).one()
    return used, reserved


async def spend_used(
    db: AsyncSession, scope: Scope, scope_id: UUID, period: Period, *, org_id: UUID | None = None
) -> Decimal:
    from app.tenancy.company_charges import accounting, company_sum

    cost = daily_cost(scope, scope_id, period, org_id=org_id)
    if scope == "tenant":
        async with accounting(db):
            return Decimal(
                str(
                    await db.scalar(select(cost + company_sum(scope_id, period.start, period.end)))
                    or 0
                )
            )
    return Decimal(str(await db.scalar(select(cost)) or 0))


async def load_tenant(db: AsyncSession, tenant_id: UUID) -> Tenant | None:
    return await db.scalar(
        select(Tenant).where(Tenant.id == tenant_id).execution_options(populate_existing=True)
    )


async def load_org(db: AsyncSession, org_id: UUID) -> Organization | None:
    return await db.scalar(
        select(Organization)
        .where(Organization.id == org_id)
        .execution_options(populate_existing=True)
    )


async def member_limit(db: AsyncSession, org: Organization, user_id: UUID) -> Decimal | None:
    """The user's limit in ``org``: their own value, else the organization default."""
    member = await org_member(db, org.id, user_id)
    own = member.monthly_spend_limit if member else None
    return own if own is not None else decimal_limit(org.settings.get("default_member_limit"))


async def subject_states(
    db: AsyncSession,
    subject: Subject,
    tenant: Tenant | None,
    month: Period,
    week: Period | None,
    *,
    member_month_balance: tuple[Decimal, Decimal] | None = None,
) -> tuple[LimitState, ...]:
    org = await load_org(db, subject.org_id)
    states: list[LimitState] = []

    async def add(
        scope: Scope,
        sid: UUID,
        value: Decimal | None,
        period: Period,
        source: Literal["member", "org_default"] | None = None,
    ) -> None:
        if value is None:
            return
        if member_month_balance is None:
            used = await spend_used(db, scope, sid, period, org_id=subject.org_id)
            held = Decimal(0)
        elif scope == "user" and period.kind == "month":
            used, held = member_month_balance
        else:
            used, held = await spend_balance(
                db, subject.tenant_id, scope, sid, period, org_id=subject.org_id
            )
        states.append(LimitState(scope, sid, value, used, period, source, held))

    if tenant is not None:
        await add(
            "tenant", tenant.id, decimal_limit(tenant.limits.get("monthly_spend_limit")), month
        )
    if org is not None:
        await add("org", org.id, org.monthly_spend_limit, month)
        member = await org_member(db, org.id, subject.user_id)
        for period, own, default_key in (
            (week, member.weekly_spend_limit if member else None, "default_member_weekly_limit"),
            (month, member.monthly_spend_limit if member else None, "default_member_limit"),
        ):
            if period is not None:
                value = own if own is not None else decimal_limit(org.settings.get(default_key))
                await add(
                    "user",
                    subject.user_id,
                    value,
                    period,
                    "member" if own is not None else "org_default",
                )
    if subject.agent_id is not None:
        limit = await db.scalar(
            select(Agent.monthly_spend_limit).where(Agent.id == subject.agent_id)
        )
        await add("agent", subject.agent_id, limit, month)
    return tuple(states)


async def limit_states(db: AsyncSession, subject: Subject) -> tuple[LimitState, ...]:
    tenant = await load_tenant(db, subject.tenant_id)
    moment = datetime.now(UTC)
    settings = tenant.settings if tenant else None
    month = period_of(settings, moment)
    week = period_of(settings, moment, kind="week")
    return await subject_states(db, subject, tenant, month, week)
