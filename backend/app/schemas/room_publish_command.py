from typing import Literal
from uuid import UUID

from pydantic import Field

from app.schemas.room_command_base import RoomCommandBase


class RoomPublish(RoomCommandBase):
    operation: Literal["room_publish"]
    assignment_id: UUID = Field(alias="assignmentId")
    result_id: UUID = Field(alias="resultId")
    expected_version: int = Field(alias="expectedVersion", strict=True, ge=1)
