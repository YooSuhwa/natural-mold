"""A requester's choice of an immutable published result for the next responsible agent."""

from typing import Literal, Self
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, model_validator


class RoomResultReference(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    result_id: UUID = Field(alias="resultId")
    version: int = Field(strict=True, ge=1, le=2_147_483_647)


class RoomHandoff(RoomResultReference):
    materials: tuple[RoomResultReference, ...] = Field(
        default=(), max_length=15, exclude_if=lambda value: not value
    )
    purpose: Literal["investigate", "draft", "review", "aggregate"]

    @model_validator(mode="after")
    def distinct_results(self) -> Self:
        ids = {self.result_id, *(material.result_id for material in self.materials)}
        if len(ids) != len(self.materials) + 1:
            raise ValueError("Each handoff result must be selected only once")
        return self
