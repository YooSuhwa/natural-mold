"""Emergency stop shapes (feature plan v2 순번 13, 17.4)."""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Literal, Self

from pydantic import BaseModel, Field, model_validator


class EmergencyStopCreate(BaseModel):
    scope_type: Literal["agent", "user", "mcp_server", "tool"]
    scope_id: uuid.UUID | None = None
    resource_key: str | None = Field(default=None, min_length=1, max_length=120)
    reason: str = Field(min_length=1, max_length=500)

    @model_validator(mode="after")
    def target(self) -> Self:
        if self.scope_type == "tool":
            if not self.resource_key:
                raise ValueError("중지할 도구를 선택해 주세요.")
            expected = uuid.uuid5(uuid.NAMESPACE_URL, self.resource_key)
            if self.scope_id is not None and self.scope_id != expected:
                raise ValueError("선택한 도구와 중지 대상이 일치하지 않습니다.")
            self.scope_id = expected
        elif not self.scope_id or self.resource_key is not None:
            raise ValueError("중지 대상을 확인해 주세요.")
        return self


class EmergencyStopRelease(BaseModel):
    reason: str = Field(min_length=1, max_length=500)


class EmergencyStopState(BaseModel):
    block_received: bool
    new_calls_blocked: bool
    runs_cancel_requested: int
    runs_cancel_confirmed: int
    schedules_paused: int
    deployments_disabled: int
    approvals_canceled: int
    external_side_effects: Literal["unknown"]


class EmergencyStopView(BaseModel):
    id: uuid.UUID
    scope_type: str
    scope_id: uuid.UUID
    resource_key: str | None = None
    scope_name: str
    status: str
    reason: str
    stopped_by: uuid.UUID | None
    stopped_at: datetime
    released_by: uuid.UUID | None
    released_at: datetime | None
    release_reason: str | None
    state: EmergencyStopState


class EmergencyStopPage(BaseModel):
    items: list[EmergencyStopView]
