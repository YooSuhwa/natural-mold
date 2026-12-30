from datetime import date
from typing import Literal
from uuid import UUID

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field

Period = Literal["7d", "30d", "90d"]
Kind = Literal["self", "agent", "org", "tenant"]
Failure = Literal[
    "provider_timeout",
    "provider_budget_exceeded",
    "llm_credential_required",
    "model_refused",
    "output_truncated",
    "repeated_steps",
    "runtime_error",
    "worker_lost",
    "stream_error",
    "other",
]
Outcome = Literal["completed", "failed", "interrupted", "canceled", "running", "canceling", "stale"]


class Filters(BaseModel):
    model_config = ConfigDict(extra="forbid")
    period: Period = "30d"
    scope: Kind | None = None
    org_id: UUID | None = None
    path: Literal["web_chat"] = "web_chat"
    as_of: AwareDatetime | None = None


class Page(Filters):
    cursor: str | None = Field(None, max_length=1024)
    limit: int = Field(25, ge=1, le=100)


class Agents(Page):
    attention: Literal["fail"] | None = None
    sort: Literal["name", "n", "bad", "sr", "p95", "cost", "recent"] | None = None
    order: Literal["asc", "desc"] = "desc"


class Costs(Filters):
    attention: Literal["limit"] | None = None


class Runs(Page):
    day: date | None = None
    status: Outcome | None = None
    error_code: Failure | None = None
