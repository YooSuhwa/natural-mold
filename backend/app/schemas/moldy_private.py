from datetime import datetime
from typing import Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, SecretStr


class StartPrivate(BaseModel):
    model_config = ConfigDict(extra="forbid")
    model_id: UUID


class ReleaseTab(BaseModel):
    model_config = ConfigDict(extra="forbid")
    resume: SecretStr = Field(min_length=32, max_length=128)


class PrivateMessage(BaseModel):
    role: Literal["user", "assistant"]
    text: str


class Snapshot(BaseModel):
    session_id: UUID
    expires_at: datetime
    revision: int
    messages: list[PrivateMessage]
    pending: bool


class OpenTab(Snapshot):
    lease: str


class PrivateTurn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    request_id: UUID
    revision: int = Field(ge=0)
    text: SecretStr = Field(min_length=1, max_length=8000)
