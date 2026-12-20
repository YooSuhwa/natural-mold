from __future__ import annotations

import uuid
from datetime import datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, computed_field, field_serializer

from app.models.conversation_run_input import REFUSED_PAYLOAD_DIGEST, JsonValue
from app.schemas.chat_resource_context import (
    INTERNAL_RESOURCE_CONTEXT_KEY,
    PUBLIC_RESOURCE_CONTEXT_KEY,
    FrozenChatResourceContext,
    PublicChatResourceReference,
)
from app.schemas.conversation_graph_input import OMITTED_MEDIA_KEY, PublicGraphInput
from app.schemas.moldy import MainContext
from app.schemas.tool_connection_wait import QueueConnectionWait


class QueueSelection(BaseModel):
    model_config = ConfigDict(extra="forbid")
    position: int = Field(ge=0, lt=256)
    kind: Literal["agent", "skill", "tool", "mcp_tool", "room"]
    id: uuid.UUID
    revision: str = Field(min_length=1, max_length=128)


class QueueFeature(BaseModel):
    model_config = ConfigDict(extra="forbid")
    position: int = Field(ge=0, lt=256)
    kind: Literal["feature"]
    operation: Literal["agent.draft", "task.start"]


class ConversationRunInputResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    conversation_id: uuid.UUID
    run_id: uuid.UUID | None
    client_request_id: str
    source: str
    status: str
    priority: int
    position: int
    revision: int
    input_payload: dict[str, JsonValue]
    attachment_ids: list[str]
    checkpoint_id: str | None
    claimed_at: datetime | None
    created_at: datetime
    updated_at: datetime
    connection_wait: QueueConnectionWait | None = None
    selection_unavailable: bool = Field(default=False, exclude_if=lambda value: not value)
    selection_refs: list[QueueSelection | QueueFeature] = Field(
        default_factory=list, exclude_if=lambda value: not value
    )
    protected_text_actions: list[str] | None = Field(
        default=None, exclude_if=lambda value: value is None
    )
    expected_predecessor_run_id: uuid.UUID | None = None

    @computed_field
    @property
    def resource_context(self) -> list[PublicChatResourceReference]:
        raw = self.input_payload.get(INTERNAL_RESOURCE_CONTEXT_KEY)
        if raw is None:
            return []
        context = FrozenChatResourceContext.model_validate(raw)
        return [item.to_public_reference() for item in context.resources]

    @field_serializer("input_payload")
    def serialize_input_payload(self, value: dict[str, JsonValue]) -> dict[str, JsonValue]:
        payload = {
            key: item
            for key, item in value.items()
            if key
            not in {
                PUBLIC_RESOURCE_CONTEXT_KEY,
                INTERNAL_RESOURCE_CONTEXT_KEY,
                REFUSED_PAYLOAD_DIGEST,
            }
        }
        messages = payload.get("messages")
        if isinstance(messages, list):
            payload["messages"] = [_public_message(message) for message in messages]
        return payload


def _public_message(message: JsonValue) -> JsonValue:
    if isinstance(message, dict):
        metadata = message.get("additional_kwargs")
        if isinstance(metadata, dict) and OMITTED_MEDIA_KEY in metadata:
            public = {key: value for key, value in message.items() if key != "additional_kwargs"}
            metadata = {key: value for key, value in metadata.items() if key != OMITTED_MEDIA_KEY}
            if metadata:
                public["additional_kwargs"] = metadata
            return public
    return message


class ConversationRunInputListResponse(BaseModel):
    model_config = ConfigDict(frozen=True)

    queue_paused: bool
    items: list[ConversationRunInputResponse]


class ConversationRunInputEditRequest(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid", hide_input_in_errors=True)

    action_id: uuid.UUID | None = None
    main: MainContext | None = None

    expected_revision: int = Field(ge=1)
    input: PublicGraphInput[JsonValue]


class ConversationRunInputReorderRequest(BaseModel):
    model_config = ConfigDict(frozen=True)

    ordered_input_ids: list[uuid.UUID]
    expected_revisions: dict[uuid.UUID, int]


class ConversationRunInputPromoteRequest(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid", hide_input_in_errors=True)

    action_id: uuid.UUID | None = None
    main: MainContext | None = None
    expected_predecessor_run_id: uuid.UUID | None = None

    expected_revision: int = Field(ge=1)
    target_run_id: uuid.UUID | None = None
