"""Recipient-specific authors and mention candidates used by the Room timeline."""

from typing import Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field
from pydantic.alias_generators import to_camel

from app.schemas.auth import AvatarColor

type ParticipantKind = Literal["user", "agent"]
type AuthorKind = Literal["user", "agent", "system", "anonymous", "unverified"]


class _RoomAuthorDisplay(BaseModel):
    model_config = ConfigDict(alias_generator=to_camel, populate_by_name=True, frozen=True)

    v: Literal[1] = 1
    current_display_name: str | None = None
    avatar_ref: str | None = None
    avatar_initials: str | None = None
    avatar_color: AvatarColor | None = None
    role_label: str | None = None
    owner_display_name: str | None = None
    public_suffix: str | None = None
    is_self: bool = False


class RoomTimelineAuthor(_RoomAuthorDisplay):
    kind: AuthorKind
    id: UUID | None = None
    display_name: str | None = None


class RoomRosterEntry(_RoomAuthorDisplay):
    description: str | None = None
    kind: ParticipantKind
    id: UUID
    display_name: str
    is_team_lead: bool = Field(default=False, exclude_if=lambda value: not value)
    can_mention: bool
    can_request: bool


class RoomAuthorRoster(BaseModel):
    participants: list[RoomRosterEntry]
