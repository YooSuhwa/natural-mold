"""A requester can add text to one addressed Room attempt."""

from typing import Literal
from uuid import UUID

from pydantic import Field

from app.schemas.room_command_base import RoomCommandBase


class RoomFollowup(RoomCommandBase):
    operation: Literal["room_followup"]
    assignment_id: UUID = Field(alias="assignmentId")
    text: str = Field(min_length=1, max_length=16000, repr=False)
