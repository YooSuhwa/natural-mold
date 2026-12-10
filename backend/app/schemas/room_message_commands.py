"""Room posts carry explicit recipients. Display text has no routing semantics."""

from typing import Annotated, Literal, Self
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, model_validator

from app.schemas.room_command_base import RoomCommandBase

RoomBody = Annotated[str, Field(min_length=1, max_length=8000)]


class RoomRecipient(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    kind: Literal["user", "agent"]
    id: UUID


class RoomPost(RoomCommandBase):
    operation: Literal["room_post"]
    text: RoomBody
    aggregate_agent_id: UUID | None = Field(
        default=None, alias="aggregateAgentId", exclude_if=lambda value: value is None
    )
    builder_return_session_id: UUID | None = Field(default=None, alias="builderReturnSessionId")
    request_agent: bool = Field(default=False, strict=True, alias="requestAgent")
    audience: Literal["room", "humans"] = "room"
    recipient_ids: list[RoomRecipient] = Field(
        default_factory=list, max_length=32, alias="recipientIds"
    )
    reply_to_message_id: UUID | None = Field(default=None, alias="replyToMessageId")
    file_version_ids: list[UUID] = Field(
        default_factory=list, max_length=10, alias="fileVersionIds"
    )

    result_file_format: Literal["text", "markdown"] | None = Field(
        default=None, alias="resultFileFormat"
    )

    @model_validator(mode="after")
    def check_recipients(self) -> Self:
        if self.aggregate_agent_id is not None:
            agents = {recipient.id for recipient in self.recipient_ids if recipient.kind == "agent"}
            if (
                not 2 <= len(agents) <= 8
                or self.aggregate_agent_id not in agents
                or self.audience != "room"
            ):
                raise ValueError("Synthesis requires a final agent among the selected agents")
        if self.builder_return_session_id and (
            self.audience != "room"
            or self.request_agent
            or self.reply_to_message_id is None
            or len(self.recipient_ids) != 1
            or not self.ids("agent")
            or self.file_version_ids
            or self.result_file_format is not None
        ):
            raise ValueError(
                "A builder return must address its created agent and reference its source"
            )
        if self.request_agent and (
            self.audience != "room" or self.recipient_ids or self.reply_to_message_id is not None
        ):
            raise ValueError("An untargeted request must be a top-level room post")
        if len(set(self.recipient_ids)) != len(self.recipient_ids):
            raise ValueError("Duplicate recipients")
        if self.audience == "humans" and any(r.kind == "agent" for r in self.recipient_ids):
            raise ValueError("Human-only posts cannot assign an agent")
        if self.result_file_format and not self.ids("agent"):
            raise ValueError("File output requires an assigned agent")
        if len(set(self.file_version_ids)) != len(self.file_version_ids):
            raise ValueError("Duplicate file versions")
        return self

    def ids(self, kind: Literal["user", "agent"]) -> tuple[UUID, ...]:
        return tuple(sorted(item.id for item in self.recipient_ids if item.kind == kind))


class RoomRevisionCommand(RoomCommandBase):
    message_id: UUID = Field(alias="messageId")
    expected_version: int = Field(ge=1, strict=True, alias="expectedVersion")


class RoomEdit(RoomRevisionCommand):
    operation: Literal["room_edit"]
    text: RoomBody


class RoomDelete(RoomRevisionCommand):
    operation: Literal["room_delete"]


class RoomHide(RoomRevisionCommand):
    operation: Literal["room_hide"]
    reason: Literal["personal_data", "inappropriate", "other"]


RoomMessageCommand = RoomPost | RoomEdit | RoomDelete | RoomHide
