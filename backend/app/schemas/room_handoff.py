"""A requester's choice of an immutable published result for the next responsible agent."""

from typing import Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field


class RoomHandoff(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    result_id: UUID = Field(alias="resultId")
    version: int = Field(strict=True, ge=1, le=2_147_483_647)
    purpose: Literal["investigate", "draft", "review", "aggregate"]
