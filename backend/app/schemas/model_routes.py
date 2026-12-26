from datetime import datetime
from typing import Literal
from urllib.parse import urlsplit
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, field_validator

from app.outbound.destination import OutboundBlockedError, require_https
from app.outbound.hosts import validate_host_pattern


class RouteInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    credential_id: UUID
    provider: str = Field(min_length=1, max_length=50)
    model_name: str = Field(min_length=1, max_length=200)
    base_url: str | None = Field(default=None, max_length=500)
    priority: int = Field(default=0, ge=0, le=2_147_483_647, strict=True)
    enabled: bool = Field(default=True, strict=True)

    @field_validator("base_url")
    @classmethod
    def _endpoint(cls, value: str | None) -> str | None:
        if not value:
            return None
        try:
            url = urlsplit(value)
            if (
                not url.hostname
                or url.username is not None
                or url.port == 0
                or url.query
                or url.fragment
                or "*" in url.hostname
                or "\\" in value
                or any(char.isspace() or not char.isprintable() for char in value)
            ):
                raise ValueError
            require_https(url.scheme, validate_host_pattern(url.hostname))
        except (ValueError, OutboundBlockedError):
            raise ValueError("모델 서버 주소를 확인해 주세요.") from None
        return value.rstrip("/")


class RouteUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")
    items: list[RouteInput] = Field(max_length=100)


class LiveState(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    live_state: Literal["closed", "open", "half_open"] = "closed"
    open_until: datetime | None = None
    last_error_kind: str | None = None


class RouteView(RouteInput, LiveState):
    id: UUID
    row_version: int


class RouteList(BaseModel):
    items: list[RouteView]
    updated_at: datetime
    health: LiveState
    health_version: str
