from __future__ import annotations

from datetime import datetime
from typing import Annotated, Any, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, StringConstraints, model_validator

from app.models.conversation_run_steer import ConversationRunSteer

SteerText = Annotated[
    str,
    StringConstraints(strip_whitespace=True, min_length=1, max_length=12000, pattern=r"^[^\x00]*$"),
]


class SteerAttachment(BaseModel):
    """An upload of this conversation, as a message's attachments are sent."""

    model_config = ConfigDict(extra="forbid")

    id: UUID


class ConversationRunSteerCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    client_request_id: UUID
    text: SteerText
    queue_if_completed: bool = False
    # Attachments and resource references go with the instruction when the installation
    # allows it (``CHAT_STEER_ATTACHMENTS_ENABLED``); handled as a run's own input is.
    attachments: list[SteerAttachment] = Field(default_factory=list, max_length=10)
    resource_context: list[dict[str, Any]] | None = Field(default=None, max_length=20)


class ConversationRunSteerResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    run_id: UUID
    conversation_id: UUID
    client_request_id: UUID
    sequence: int
    text: str
    # ``user_steer`` is what the user typed; anything else was sent by an agent.
    source: str = "user_steer"
    # ``held``: received while the run waits for an approval; applied by the run that resumes.
    status: Literal["pending", "held", "applied", "queued", "needs_review"]
    created_at: datetime
    applied_at: datetime | None
    queued_input_id: UUID | None
    attachment_ids: list[UUID] = Field(default_factory=list)
    # The references as the client named them; never the resolved text.
    resources: list[dict[str, Any]] = Field(default_factory=list)

    @model_validator(mode="before")
    @classmethod
    def _references(cls, value: Any) -> Any:
        if isinstance(value, ConversationRunSteer):
            from app.services.steer_inputs import public_references

            return {
                **{key: getattr(value, key) for key in cls.model_fields if hasattr(value, key)},
                "attachment_ids": [UUID(item) for item in value.attachment_ids or []],
                "resources": public_references(value.resource_context),
            }
        return value
