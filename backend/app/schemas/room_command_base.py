"""Shared fields for a single authenticated Room write intent."""

from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field


class RoomCommandBase(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    client_request_id: UUID = Field(alias="clientRequestId")
