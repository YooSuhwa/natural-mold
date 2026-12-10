"""A fixed owner's explicit grant for one Room trigger."""

from datetime import datetime
from decimal import Decimal
from typing import Literal, Self
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, model_validator


class RoomConnectionOption(BaseModel):
    id: UUID
    name: str | None
    required: bool


class RoomTiming(BaseModel):
    model_config = ConfigDict(extra="forbid")
    kind: Literal["interval", "cron", "once"]
    config: dict
    timezone: str = Field(default="Asia/Seoul", max_length=80)


class RoomAutomationCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")
    agent_id: UUID
    name: str = Field(min_length=1, max_length=100)
    instruction: str = Field(min_length=1, max_length=8000, repr=False)
    allowed_credential_ids: list[UUID] = Field(max_length=64)
    max_cost_usd: Decimal = Field(gt=0, max_digits=18, decimal_places=8)
    kind: Literal["schedule", "webhook"]
    schedule: RoomTiming | None = None

    @model_validator(mode="after")
    def validate_grant(self) -> Self:
        if (self.kind == "schedule") != (self.schedule is not None):
            raise ValueError("Only schedules carry timing")
        if len(set(self.allowed_credential_ids)) != len(self.allowed_credential_ids):
            raise ValueError("Duplicate allowed credential")
        if not self.name.strip() or not self.instruction.strip():
            raise ValueError("Name and instruction are required")
        return self


class RoomAutomationView(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: UUID
    room_id: UUID
    agent_id: UUID
    name: str | None
    kind: Literal["schedule", "webhook"]
    status: Literal["active", "paused", "finished", "revoked"]
    next_fire_at: datetime | None
    schedule: RoomTiming | None
    max_cost_usd: Decimal
    allowed_credential_ids: list[UUID]


class CreatedRoomAutomation(BaseModel):
    automation: RoomAutomationView
    token: str | None = Field(default=None, repr=False)


class RoomSignal(BaseModel):
    model_config = ConfigDict(extra="forbid")
    event_id: str = Field(min_length=1, max_length=200)


class RoomAutomationReceipt(BaseModel):
    automation_id: UUID
    occurrence_id: UUID
    request_id: UUID
    message_id: UUID
