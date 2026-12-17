from datetime import datetime
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from pydantic import BaseModel, ConfigDict, Field, field_validator


class TimezoneChoice(BaseModel):
    model_config = ConfigDict(extra="forbid")
    timezone: str | None = Field(
        max_length=100, pattern=r"^[A-Za-z0-9_+.-]+(?:/[A-Za-z0-9_+.-]+)*$"
    )

    @field_validator("timezone")
    @classmethod
    def valid_zone(cls, value: str | None) -> str | None:
        if value is None:
            return None
        if value.startswith(("right/", "posix/")) or value in ("localtime", "posixrules"):
            raise ValueError("Use an IANA timezone")
        try:
            ZoneInfo(value)
        except (ValueError, ZoneInfoNotFoundError):
            raise ValueError("Use an IANA timezone") from None
        return value


class OrganizationTimezone(TimezoneChoice):
    updated_at: datetime
