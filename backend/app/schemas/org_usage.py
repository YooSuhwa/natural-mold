"""Organization usage views (plan 9.6 ``can_view_usage``, S26; H-03)."""

from datetime import date
from uuid import UUID

from pydantic import BaseModel


class UsageTotals(BaseModel):
    total_tokens_in: int = 0
    total_tokens_out: int = 0
    total_cost_usd: float = 0.0
    request_count: int = 0


class OrgUsageSummary(UsageTotals):
    org_id: UUID
    from_date: date
    to_date: date


class OrgMemberUsage(UsageTotals):
    user_id: UUID
    display_name: str


class OrgAgentUsage(UsageTotals):
    agent_id: UUID
    agent_name: str


class OrgMemberUsagePage(BaseModel):
    org_id: UUID
    from_date: date
    to_date: date
    items: list[OrgMemberUsage]


class OrgAgentUsagePage(BaseModel):
    org_id: UUID
    from_date: date
    to_date: date
    items: list[OrgAgentUsage]


class OrgCallUsage(BaseModel):
    key: str
    calls: int
    sends: int
    failed: int
    cost_usd: float
    unknown_cost_calls: int
    cache_read_tokens: int
    p50_ms: int | None
    p95_ms: int | None


class OrgCallsPage(BaseModel):
    items: list[OrgCallUsage]
    total_cost_usd: float


class OrgAttempt(BaseModel):
    run_id: UUID | None
    purpose: str
    model: str | None
    transport: str | None
    status: str
    error_kind: str | None
    http_status: int | None
    provider_request_id: str | None
    first_token_ms: int | None
    cost_source: str | None


class OrgAttemptsPage(BaseModel):
    items: list[OrgAttempt]
    next_cursor: str | None


class OrgToolUsage(BaseModel):
    resource_key: str | None
    name: str
    calls: int
    success: int
    refused: int
    unknown: int
    p50_ms: int | None


class OrgToolsPage(BaseModel):
    items: list[OrgToolUsage]


class OrgApprovalUsage(BaseModel):
    risk_tier: int
    asked: int
    approved: int
    rejected: int
    expired: int
    p50_seconds: float | None


class OrgApprovalsPage(BaseModel):
    items: list[OrgApprovalUsage]
