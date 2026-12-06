"""One requester answers the exact current question shown by the room projection."""

from typing import Annotated, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field

from app.schemas.room_command_base import RoomCommandBase
from app.schemas.room_connection_answer import RoomConnectionAnswer


class RoomTextAnswer(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    kind: Literal["text"]
    text: str = Field(min_length=1, max_length=8000)


class RoomOptionAnswer(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    kind: Literal["option"]
    option_index: int = Field(alias="optionIndex", ge=0, le=31, strict=True)


class RoomMultipleOptionsAnswer(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    kind: Literal["options"]
    option_indices: list[Annotated[int, Field(ge=0, le=31, strict=True)]] = Field(
        alias="optionIndices", min_length=1, max_length=32
    )


class RoomAnswer(RoomCommandBase):
    operation: Literal["room_answer"]
    assignment_id: UUID = Field(alias="assignmentId")
    wait_id: UUID = Field(alias="waitId")
    answer_token: str = Field(alias="answerToken", pattern="^[0-9a-f]{64}$")
    answer: RoomTextAnswer | RoomOptionAnswer | RoomMultipleOptionsAnswer | RoomConnectionAnswer = (
        Field(discriminator="kind")
    )
