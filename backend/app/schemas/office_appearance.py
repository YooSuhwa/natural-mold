"""The seven saved slots of the office avatar. Expressions are transient."""

from typing import Annotated, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field

from app.schemas.room import RoomAgentRole, RoomTimestamp
from app.schemas.room_authors import RoomRosterEntry


class OfficeAppearance(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    tint: Annotated[str, Field(pattern=r"^#[0-9a-fA-F]{6}$", min_length=7, max_length=7)]
    shape: Literal["normal", "tall", "chubby", "mini"]
    top: Literal["sprout", "flower", "antenna", "none"]
    head: Literal[
        "none",
        "mailcap",
        "headphones",
        "hardhat",
        "beret",
        "crown",
        "ribbon",
        "beanie",
        "party",
        "chef",
    ]
    face: Literal["none", "glasses", "sunglasses", "monocle", "heart"]
    neck: Literal["none", "bowtie", "scarf", "tie", "bell"]
    hand: Literal[
        "none", "book", "mug", "wrench", "magnifier", "pencil", "pea-pod-cushion", "leaf-coaster"
    ]


class SaveOfficeAppearance(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    expected_version: int = Field(ge=0, lt=2_147_483_647)
    appearance: OfficeAppearance | None


class SavedOfficeAppearance(BaseModel):
    """The client resolves missing or retired items against its own catalog and ID defaults."""

    tint: str | None = None
    shape: str | None = None
    top: str | None = None
    head: str | None = None
    face: str | None = None
    neck: str | None = None
    hand: str | None = None


class AgentOfficeAppearance(BaseModel):
    agent_id: UUID
    version: int
    appearance: SavedOfficeAppearance | None
    can_edit: bool


class OfficeAgentMember(BaseModel):
    agent_id: UUID
    role: RoomAgentRole
    availability: Literal["available", "unavailable"]


class OfficePendingRequest(BaseModel):
    message_id: UUID
    received_at: RoomTimestamp


class OfficeRoomRoster(BaseModel):
    room_name: str | None
    participants: list[RoomRosterEntry]
    agents: list[OfficeAgentMember]
    appearances: list[AgentOfficeAppearance]
    permissions: list[str]
    read_only: bool
    pending_requests: list[OfficePendingRequest] = Field(default_factory=list)
