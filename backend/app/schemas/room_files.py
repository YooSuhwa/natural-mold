"""Public fields for one checked immutable version; physical source IDs stay private."""

from datetime import datetime
from typing import Annotated, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field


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


class PublishRoomFile(BaseModel):
    model_config = ConfigDict(extra="forbid")
    client_request_id: UUID
    sha256: Annotated[str, Field(pattern=r"^[0-9a-f]{64}$")]
