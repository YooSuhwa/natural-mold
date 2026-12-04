"""Room management shapes. User-authored room content has a separate admission path."""

from datetime import datetime
from typing import Annotated, Literal
from uuid import UUID

from pydantic import AfterValidator, BaseModel, ConfigDict, Field

from app.services.tenants.versioning import utc_timestamp

RoomResponseMode = Literal["mention_only", "suggest", "automatic"]
RoomAgentRole = Literal["member", "researcher", "writer", "reviewer"]
RoomMemberRole = Literal["owner", "manager", "editor", "member"]
RoomMemberSource = Literal["owner", "direct", "group"]
RoomTimestamp = Annotated[datetime, AfterValidator(utc_timestamp)]


class RoomLifecycleCommand(BaseModel):
    model_config = ConfigDict(extra="forbid")


class RoomCreate(RoomLifecycleCommand):
    request_id: UUID | None = None


class RoomUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    response_mode: RoomResponseMode


class RoomActivity(BaseModel):
    unread: bool = False
    badge_count: int = 0
    decisions: int = 0
    running: bool = False


class RoomSummary(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    name: str | None
    purpose: str | None
    response_mode: RoomResponseMode
    activity: RoomActivity | None = Field(default=None, exclude_if=lambda value: value is None)
    created_at: RoomTimestamp
    updated_at: RoomTimestamp
    last_activity_at: RoomTimestamp
    archived_at: RoomTimestamp | None


class RoomDetail(RoomSummary):
    location_scope: str | None = None
    owner_user_id: UUID
    permissions: list[str]
    metadata_version: int = 0
    instruction_version: int = 0
    instructions: str | None = None
    instruction_file_version_ids: list[UUID] = Field(default_factory=list)
    text_commands_available: bool = Field(
        default=False, serialization_alias="textCommandsAvailable"
    )


class RoomCreateResult(RoomDetail):
    projection_status: Literal["confirmed", "pending"]


class RoomPage(BaseModel):
    attention: list[RoomSummary] = Field(default_factory=list, exclude_if=lambda value: not value)
    items: list[RoomSummary]
    has_more: bool
    pinned: RoomSummary | None


class RoomLifecycle(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    archived_at: RoomTimestamp | None


class RoomGovernance(RoomLifecycle):
    permissions: list[str]


class _RoomAgentRole(BaseModel):
    model_config = ConfigDict(extra="forbid")

    role: RoomAgentRole


class RoomAgentUpdate(_RoomAgentRole):
    is_team_lead: bool | None = None


class RoomAgentInvite(_RoomAgentRole):
    agent_id: UUID


class RoomAgentCandidate(BaseModel):
    agent_id: UUID
    display_name: str


class RoomAgentCandidates(BaseModel):
    items: list[RoomAgentCandidate]


class RoomAgentOut(RoomAgentCandidate):
    is_team_lead: bool = Field(default=False, exclude_if=lambda value: not value)
    role: RoomAgentRole
    availability: Literal["available", "unavailable"]


class RoomHumanOut(BaseModel):
    user_id: UUID
    display_name: str
    role: RoomMemberRole
    sources: list[RoomMemberSource]


class RoomParticipants(BaseModel):
    humans: list[RoomHumanOut]
    agents: list[RoomAgentOut]
