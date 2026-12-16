"""Reader DTOs shared by the Room snapshot and its AG-UI observation."""

from typing import Annotated, Any, Literal, Self
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, model_validator
from pydantic.alias_generators import to_camel

from app.schemas.room import RoomTimestamp
from app.schemas.room_authors import RoomRosterEntry, RoomTimelineAuthor
from app.schemas.room_handoff import RoomHandoff


class _TimelineModel(BaseModel):
    model_config = ConfigDict(alias_generator=to_camel, populate_by_name=True, extra="forbid")


class RoomTimelineMessage(_TimelineModel):
    id: UUID
    thread_id: UUID
    reply_to_id: UUID | None = None
    assignment_id: UUID | None = None
    version: int = Field(ge=1)
    state: Literal["posted", "edited", "deleted", "hidden"]
    created_at: RoomTimestamp
    body: str | None = None
    author: RoomTimelineAuthor
    automation_kind: Literal["schedule", "webhook"] | None = Field(
        default=None, exclude_if=lambda value: value is None
    )
    work_request: Literal[True] | None = Field(default=None, exclude_if=lambda value: value is None)
    mentions: list[RoomTimelineAuthor] = Field(default_factory=list)
    can_edit: bool = False
    can_delete: bool = False
    can_hide: bool = False


class RoomPeerExchange(_TimelineModel):
    id: UUID
    recipient: RoomTimelineAuthor
    detail_assignment_id: UUID | None = Field(default=None, exclude_if=lambda value: value is None)
    asked_at: RoomTimestamp
    replied_at: RoomTimestamp | None = Field(default=None, exclude_if=lambda value: value is None)
    replied: bool
    late: bool = Field(default=False, exclude_if=lambda value: not value)
    question: str | None = Field(default=None, exclude_if=lambda value: value is None)
    reply: str | None = Field(default=None, exclude_if=lambda value: value is None)


class RoomPlanProgress(_TimelineModel):
    purpose: Literal["opinion", "investigate", "draft", "review", "aggregate"]
    output: Literal["opinion", "contribution", "final"]
    state: Literal["running", "completed", "stopped", "awaiting_publication"]


class RoomTimelineAssignment(_TimelineModel):
    plan_step: RoomPlanProgress | None = Field(default=None, exclude_if=lambda value: value is None)
    id: UUID
    request_id: UUID
    message_id: UUID
    task_id: UUID
    attempt_no: int = Field(ge=1)
    version: int = Field(ge=1)
    status: Literal["queued", "running", "waiting", "completed", "failed", "canceled", "rejected"]
    wait_reason: str | None = None
    assignee: RoomTimelineAuthor
    peer_exchanges: list[RoomPeerExchange] = Field(
        default_factory=list, exclude_if=lambda rows: not rows
    )
    detail_allowed: bool = False
    can_cancel: bool = False
    can_publish: bool = False
    can_retry: bool = False
    handoff: RoomHandoff | None = Field(default=None, exclude_if=lambda value: value is None)
    can_handoff: bool = Field(default=False, exclude_if=lambda value: not value)
    can_followup: bool = False


class RoomTimelineProgress(_TimelineModel):
    v: Literal[1] = 1
    id: UUID
    assignment_id: UUID
    version: int = Field(ge=1)
    text: str = Field(min_length=1, repr=False)


class _RoomTimelineAnswer(_TimelineModel):
    model_config = ConfigDict(json_schema_serialization_defaults_required=True)

    answer_token: str = Field(pattern=r"^[0-9a-f]{64}$", repr=False)


class RoomTimelineTextAnswer(_RoomTimelineAnswer):
    kind: Literal["text"] = "text"
    prompt: str = Field(min_length=1, max_length=8000)


class RoomTimelineChoice(_TimelineModel):
    index: int = Field(ge=0, le=31)
    label: str = Field(min_length=1, max_length=200)


class RoomTimelineOptionAnswer(_RoomTimelineAnswer):
    kind: Literal["option"] = "option"
    prompt: str = Field(min_length=1, max_length=8000)
    options: list[RoomTimelineChoice] = Field(min_length=1, max_length=32)
    allows_custom_text: Literal[True] | None = None


class RoomTimelineMultipleOptionsAnswer(_RoomTimelineAnswer):
    kind: Literal["options"] = "options"
    prompt: str = Field(min_length=1, max_length=8000)
    options: list[RoomTimelineChoice] = Field(min_length=2, max_length=32)
    min_selections: int = Field(ge=1, le=32)
    max_selections: int = Field(ge=2, le=32)


class RoomTimelineConnectionAnswer(_RoomTimelineAnswer):
    kind: Literal["connection"] = "connection"
    attempt: int = Field(ge=1, le=2_147_483_647)
    actions: list[Literal["retry", "skip", "cancel"]] = Field(min_length=1, max_length=3)
    connection: dict[str, Any] | None = Field(default=None, exclude_if=lambda value: value is None)
    """The requester's connection in the requirement format (card flag), left out with the
    flag off; the existing fields stay. A room-client from before the field rejects an
    answer that carries it, so the web and Office bundles ship with the updated
    room-client before the flag is turned on (docs/operator-setup.md)."""


type RoomTimelineAnswer = Annotated[
    RoomTimelineTextAnswer
    | RoomTimelineOptionAnswer
    | RoomTimelineMultipleOptionsAnswer
    | RoomTimelineConnectionAnswer,
    Field(discriminator="kind"),
]


class RoomPeerReview(_TimelineModel):
    target_name: str = Field(min_length=1, max_length=100)
    question: str = Field(min_length=1, max_length=8000)


class RoomTimelineApproval(_TimelineModel):
    approval_id: UUID
    tool: Literal["current_datetime", "naver_search_news", "ask_room_agent"]
    peer: RoomPeerReview | None = Field(default=None, exclude_if=lambda value: value is None)
    decisions: tuple[Literal["approve"], Literal["reject"]] = ("approve", "reject")


class RoomTimelineItem(_TimelineModel):
    result_version: int | None = Field(default=None, ge=1, exclude_if=lambda value: value is None)
    id: UUID
    kind: Literal["wait", "result", "file", "supplement"]
    assignment_id: UUID | None = None
    message_id: UUID | None = None
    version: int = Field(ge=1)
    status: str
    body: str | None = None
    file_version_id: UUID | None = None
    name: str | None = None
    media_type: str | None = None
    byte_size: int | None = Field(default=None, ge=0)
    sha256: str | None = None
    created_at: RoomTimestamp | None = None
    can_publish: bool | None = None
    can_decide: Literal[True] | None = None
    approval: RoomTimelineApproval | None = None
    answer: RoomTimelineAnswer | None = None
    wait_reason: Literal["approval", "question", "connection"] | None = None

    @model_validator(mode="after")
    def _pending_answer(self) -> Self:
        if self.can_decide is None and self.answer is None and self.approval is None:
            return self
        if (
            self.kind != "wait"
            or self.status != "pending"
            or self.assignment_id is None
            or self.wait_reason is None
        ):
            raise ValueError("A decision requires a pending assignment wait")
        if self.answer is not None:
            reason = "connection" if self.answer.kind == "connection" else "question"
            if self.wait_reason != reason:
                raise ValueError("An answer requires a matching pending assignment wait")
        if self.approval is not None and (
            self.wait_reason != "approval"
            or not self.can_decide
            or self.approval.approval_id != self.id
        ):
            raise ValueError("An approval requires an actionable pending tool approval")
        return self


class RoomTimelineSnapshot(_TimelineModel):
    version: Literal[1] = 1
    room_id: UUID
    assignment_id: UUID | None = None
    messages: list[RoomTimelineMessage]
    assignments: list[RoomTimelineAssignment]
    progress: list[RoomTimelineProgress] = Field(default_factory=list)
    items: list[RoomTimelineItem]
    participants: list[RoomRosterEntry]
    cursor: str
    next_cursor: str | None = None

    @model_validator(mode="after")
    def _private_answers(self) -> Self:
        if any(
            (item.answer is not None or item.approval is not None)
            and item.assignment_id != self.assignment_id
            for item in self.items
        ):
            raise ValueError("An actionable wait requires its assignment detail")
        if any(entry.assignment_id != self.assignment_id for entry in self.progress):
            raise ValueError("Progress requires its assignment detail")
        return self


class RoomReadWindow(_TimelineModel):
    token: str
    rows: dict[UUID, str]


class RoomObservedRow(_TimelineModel):
    message_id: UUID
    proof: str = Field(min_length=1, max_length=300)


class RoomReadReport(_TimelineModel):
    window: str = Field(min_length=1, max_length=300)
    thread_id: UUID | None = None
    observed: list[RoomObservedRow] = Field(default_factory=list, max_length=100)
    mark_all: bool = False

    @model_validator(mode="after")
    def _one_action(self) -> Self:
        if self.mark_all == bool(self.observed) or (self.mark_all and self.thread_id is not None):
            raise ValueError("Report observed rows or explicitly mark a room read")
        return self


class RoomHistoryPage(RoomTimelineSnapshot):
    first_unread_id: UUID | None = None
    read_window: RoomReadWindow | None = None
    thread_id: UUID | None = None
    after_cursor: str | None = None

    @model_validator(mode="after")
    def _thread_scope(self) -> Self:
        if self.thread_id is not None and (
            self.assignment_id is not None
            or any(m.thread_id != self.thread_id for m in self.messages)
        ):
            raise ValueError("A thread page requires messages from the requested thread")
        return self
