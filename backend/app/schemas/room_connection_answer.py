"""Finite responses to the current requester-owned connection prompt."""

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from app.agent_runtime.runtime.connection_guard_items import AuthDecision


class RoomConnectionAnswer(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    kind: Literal["connection"]
    action: AuthDecision
    attempt: int = Field(strict=True, ge=1, le=512)
