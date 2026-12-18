"""Company operational settings and capability limits for new conversation snapshots."""

from __future__ import annotations

from typing import Literal
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from pydantic import BaseModel, ConfigDict, Field, field_validator

from app.schemas.org import RegistrationPolicy

CapabilitySetting = Literal["enabled", "opt_in", "disabled"]


class CompanyRuntimeSettings(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    artifact_write: CapabilitySetting = "enabled"
    todo: CapabilitySetting = "enabled"
    skill_approvals: Literal["legacy", "verified"] = "verified"


class CompanyExecutionSettings(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    timezone: str = Field(default="Asia/Seoul", min_length=1, max_length=128)
    schedules_max_per_user: int | None = Field(default=None, ge=1, strict=True)
    registration_policy: RegistrationPolicy | None = None
    runtime: CompanyRuntimeSettings = CompanyRuntimeSettings()

    def merged_with(self, patch: CompanyExecutionSettings | None) -> CompanyExecutionSettings:
        if patch is None:
            return self
        changes = patch.model_dump(exclude_unset=True)
        if "runtime" in changes:
            changes["runtime"] = {**self.runtime.model_dump(), **changes["runtime"]}
        return CompanyExecutionSettings.model_validate({**self.model_dump(), **changes})

    @field_validator("timezone")
    @classmethod
    def valid_zone(cls, value: str) -> str:
        try:
            ZoneInfo(value)
        except (ValueError, ZoneInfoNotFoundError):
            raise ValueError("Unknown IANA time zone") from None
        return value
