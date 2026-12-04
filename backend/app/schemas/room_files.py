"""Public fields for one checked immutable version; physical source IDs stay private."""

from datetime import datetime
from typing import Annotated, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field

from app.schemas.room_authors import RoomTimelineAuthor


class RoomFileView(BaseModel):
    id: UUID
    file_id: UUID
    version: int
    name: str
    media_type: Literal["text/plain", "text/markdown"]
    byte_size: int
    sha256: str
    created_at: datetime


class RoomFilePage(BaseModel):
    items: list[RoomFileView]


class RoomPublishedFileView(RoomFileView):
    source_kind: Literal["reference", "shared_result"]
    author: RoomTimelineAuthor | None
    related_assignment_id: UUID | None
    can_revoke: bool


class RoomPublishedFilePage(BaseModel):
    items: list[RoomPublishedFileView]


class PublishRoomFile(BaseModel):
    model_config = ConfigDict(extra="forbid")
    client_request_id: UUID
    sha256: Annotated[str, Field(pattern=r"^[0-9a-f]{64}$")]


class RenameRoomFile(BaseModel):
    model_config = ConfigDict(extra="forbid")
    client_request_id: UUID
    expected_version: Annotated[int, Field(strict=True, ge=1)]
    name: Annotated[str, Field(min_length=1, max_length=120)]
