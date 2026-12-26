"""Usage limit views and writes (plan 8.7, 9.7 ``/api/usage-limits``, S08·S10·S26; H-06)."""

from datetime import date, datetime
from decimal import Decimal
from typing import Annotated, Literal, Self
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, model_validator

from app.schemas.org_usage import UsageTotals

LimitScope = Literal["tenant", "org", "user", "agent"]


SpendAmount = Annotated[Decimal, Field(ge=0, max_digits=20, decimal_places=8)]


class MemberDefaults(BaseModel):
    week: Decimal | None
    month: Decimal | None


class OrgMemberDefaultUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    default_member_limit: SpendAmount | None = None
    default_member_weekly_limit: SpendAmount | None = None

    @model_validator(mode="after")
    def require_change(self) -> Self:
        if not self.model_fields_set:
            raise ValueError("Provide at least one member limit")
        return self


class UsageLimitView(BaseModel):
    """One scope's monthly spend limit and this month's use.

    ``monthly_spend_limit`` is the stored value of the scope; ``effective_limit`` adds the
    organization default for a user without their own value. ``parent_limit`` is the
    tightest higher limit (the cap for a save), ``allocated`` the sum of the limits set
    one tier below (company: organizations; organization: members).
    """

    scope: LimitScope
    id: UUID
    org_id: UUID | None = None
    monthly_spend_limit: Decimal | None = None
    weekly_spend_limit: Decimal | None = None
    weekly_effective_limit: Decimal | None = None
    weekly_used: Decimal | None = None
    weekly_held: Decimal | None = None
    weekly_remaining: Decimal | None = None
    weekly_resets_at: datetime | None = None
    default_member_weekly_limit: Decimal | None = None
    member_defaults: MemberDefaults | None = Field(default=None, exclude_if=lambda v: v is None)
    weekly_limits_writable: bool | None = Field(default=None, exclude_if=lambda v: v is None)
    effective_limit: Decimal | None = None
    used: Decimal
    held: Decimal = Decimal(0)
    remaining: Decimal | None = None
    resets_at: datetime
    parent_limit: Decimal | None = None
    allocated: Decimal | None = None
    default_member_limit: Decimal | None = None
    member_limit: int | None = None
    members: int | None = None
    concurrent_run_limit: int | None = None
    active_runs: int | None = None
    request_rate_limit: int | None = None


class OrgPolicyLimitView(UsageLimitView):
    """Editable organization policy, including an explicit null when uncapped."""

    member_default_cap: Decimal | None


class UsageLimitUpdate(BaseModel):
    """A full replacement of the scope's limits; omitted fields keep their value.

    ``member_limit``, ``concurrent_run_limit`` and ``request_rate_limit`` are company-only
    and ``default_member_limit`` organization-only (422 elsewhere).
    """

    model_config = ConfigDict(extra="forbid")

    monthly_spend_limit: SpendAmount | None = None
    weekly_spend_limit: SpendAmount | None = None
    default_member_limit: Decimal | None = Field(
        default=None, ge=0, max_digits=20, decimal_places=8
    )
    member_limit: int | None = Field(default=None, ge=0)
    concurrent_run_limit: int | None = Field(default=None, ge=0)
    request_rate_limit: int | None = Field(default=None, ge=0)


LimitReason = Literal["shared", "week", "month", "agent"]
Recovery = Literal["none", "reset", "policy_change"]


class MemberPeriod(BaseModel):
    period: Literal["week", "month"]
    source: Literal["member", "org_default"]
    limit: Decimal
    used: Decimal
    held: Decimal = Decimal(0)
    remaining: Decimal
    starts_at: datetime
    resets_at: datetime


class BillingMonthTotals(BaseModel):
    starts_at: datetime
    resets_at: datetime
    cost_usd: Decimal
    total_tokens: int
    request_count: int


class MyUsageLimit(BaseModel):
    """Current organization budget.

    Legacy limit, used, remaining, resets_at, blocked and blocked_scope are monthly-only
    compatibility fields pending retirement.
    """

    org_id: UUID
    resets_at: datetime
    limit: Decimal | None = None
    used: Decimal
    remaining: Decimal | None = None
    blocked: bool = False
    blocked_scope: LimitScope | None = None
    periods: list[MemberPeriod]
    available_amount: Decimal | None
    available_reason: LimitReason | None
    is_blocked: bool
    blocking_reasons: list[LimitReason]
    recovery: Recovery
    retry_at: datetime | None
    month_totals: BillingMonthTotals


class TenantOrgUsage(UsageTotals):
    org_id: UUID
    name: str
    monthly_spend_limit: Decimal | None = None


class TenantUsageSummary(UsageTotals):
    tenant_id: UUID
    from_date: date
    to_date: date
    organizations: list[TenantOrgUsage]
    company_keys: UsageTotals = UsageTotals()
