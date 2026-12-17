import re
from datetime import datetime
from typing import Literal, Self
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator


class UnitPrice(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    amount: str = Field(pattern=r"^(?:0|[1-9][0-9]{0,9})(?:\.[0-9]{1,8})?$")
    currency: Literal["USD"]


class CompanySearch(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    mode: Literal["bound", "disabled"]
    credential_id: UUID | None = None
    unit_price: UnitPrice | None = None

    @model_validator(mode="after")
    def check_key(self) -> Self:
        if (self.mode == "bound") != bool(self.credential_id):
            raise ValueError("Check selected credential")
        return self


class SearchView(BaseModel):
    mode: Literal["bound", "disabled"] | None
    credential_id: UUID | None
    unit_price: UnitPrice | None
    configured: bool
    reason: str | None
    designated_org_count: int
    updated_at: datetime


class Probe(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=False)
    credential_id: UUID
    confirm_cost: bool = Field(strict=True)
    expected_revision: datetime | None = None
    expected_price: UnitPrice | None = None

    @model_validator(mode="after")
    def consent(self) -> Self:
        if (self.expected_revision is None) != (self.expected_price is None):
            raise ValueError("Confirm both the credential revision and the price")
        if not self.confirm_cost:
            raise ValueError("Confirm cost")
        return self


class ProbeResult(BaseModel):
    outcome: str
    latency_ms: int | None
    tested_at: datetime


class WebPolicy(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    general_search_enabled: bool = Field(False, strict=True)
    fetch_enabled: bool = Field(False, strict=True)
    monthly_fetch_limit: int = Field(0, ge=0, le=2147483647, strict=True)
    max_mode: Literal["standard", "extended", "deep"] = "standard"
    allowed_domains: tuple[str, ...] = Field((), max_length=100)

    @field_validator("allowed_domains")
    @classmethod
    def domains(cls, values: tuple[str, ...]) -> tuple[str, ...]:
        names = []
        for item in values:
            host = item.lower()
            if (
                len(host) > 253
                or not re.fullmatch(r"(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z]{2,63}", host)
                or host.endswith((".local", ".localhost", ".internal"))
            ):
                raise ValueError("Use an exact public host name")
            names.append(host)
        return tuple(dict.fromkeys(names))


class WebView(BaseModel):
    policy: WebPolicy
    updated_at: datetime


class ProviderState(BaseModel):
    ready: bool
    reason: str | None


class Readiness(BaseModel):
    providers: dict[str, ProviderState]
    remaining: int
    resets_at: datetime
