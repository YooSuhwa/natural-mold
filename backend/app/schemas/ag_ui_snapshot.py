"""Conversation state used to initialize or recover a public AG-UI chat."""

from __future__ import annotations

from datetime import datetime
from typing import Annotated, Any, Literal
from uuid import UUID

from ag_ui.core import ActivityMessage, AssistantMessage, Interrupt, ToolMessage, UserMessage
from pydantic import BaseModel, ConfigDict, Field
from pydantic.alias_generators import to_camel

from app.schemas.conversation import MessagesEnvelope
from app.schemas.usage_limits import LimitReason
from app.services.partial_model_output import PartialOutput


class _SnapshotModel(BaseModel):
    model_config = ConfigDict(alias_generator=to_camel, populate_by_name=True, extra="forbid")


class SnapshotQuotaStop(BaseModel):
    """Only public recovery information from the committed usage guard message."""

    blocking_reasons: list[LimitReason] = Field(min_length=1)
    recovery: Literal["reset", "policy_change"]
    retry_at: datetime | None


class SnapshotReferenceLabel(_SnapshotModel):
    kind: Literal["file", "artifact", "conversation", "skill"]
    label: str = Field(min_length=1, max_length=255)
    version: int | None = Field(default=None, ge=1, exclude_if=lambda v: v is None)


class SnapshotAgentResult(_SnapshotModel):
    name: str = Field(min_length=1, max_length=200)
    agent_id: UUID
    conversation_id: UUID | None = Field(default=None, exclude_if=lambda value: value is None)


class AgUiSnapshotMessageLink(_SnapshotModel):
    agent_results: list[SnapshotAgentResult] | None = Field(
        default=None, min_length=1, max_length=5, exclude_if=lambda value: value is None
    )
    reference_labels: list[SnapshotReferenceLabel] | None = Field(
        default=None, max_length=8, exclude_if=lambda v: v is None
    )
    message_id: str
    unconfirmed_effect: Literal[True] | None = Field(default=None, exclude_if=lambda v: v is None)
    quota_stop: SnapshotQuotaStop | None = Field(default=None, exclude_if=lambda v: v is None)
    connection_skipped: list[dict[str, Any]] | None = Field(
        default=None, exclude_if=lambda v: v is None
    )
    """Public connection requirements of the optional tools the answer's run started
    without (on the run's last answer only)."""
    ui_message_id: str | None = None
    run_id: str | None = None
    physical_run_id: str | None = None
    checkpoint_id: str | None = None
    parent_checkpoint_id: str | None = None
    sibling_checkpoint_ids: list[str] = Field(default_factory=list)
    parent_message_id: str | None = None
    subagent_run_id: str | None = None
    parent_tool_call_id: str | None = None
    created_at: datetime | None = None


type SkillOutcome = Literal["completed", "failed"]


class AgUiApprovalDecision(_SnapshotModel):
    message_id: str
    tool_call_id: str
    physical_run_id: str
    interrupt_id: str
    action_index: int = Field(ge=0)
    decision: Literal["approve", "edit", "reject"]
    skill_outcome: SkillOutcome | None = Field(default=None, exclude_if=lambda v: v is None)
    subagent_run_id: str | None = None


class SnapshotTodo(_SnapshotModel):
    id: str
    content: str
    status: Literal["pending", "in_progress", "completed"]


class SnapshotSubagent(_SnapshotModel):
    subagent_run_id: str
    parent_tool_call_id: str | None = None
    parent_message_id: str | None = None
    parent_subagent_run_id: str | None = None
    parent_run_id: str | None = None
    run_id: str | None = None
    physical_run_id: str | None = None
    child_task_id: str | None = None
    name: str
    description: str | None = None
    status: Literal["running", "completed", "failed", "interrupted", "cancelled"]
    result: str | None = None
    error: str | None = None
    interrupt_ids: list[str] = Field(default_factory=list)
    legacy_interrupt_access: bool = False
    todos: list[SnapshotTodo] = Field(default_factory=list)


class SnapshotConnectionWaitSlot(_SnapshotModel):
    """A checkpoint wait's auth interrupt at the attempt the wait holds (3-1)."""

    interrupt_id: str
    auth_request_id: str | None = None
    attempt: int


class SnapshotConnectionWait(_SnapshotModel):
    """One of the viewer's own connection waits (2-7). ``source_run_id`` is the failed or
    interrupted run of a retry or checkpoint wait, null for an input wait.
    ``check_requested`` is the wait GET's: a check was ever asked for (``check_seq > 0``).
    A retry wait the user's own retry ended is ``superseded`` with ``continuation``
    ``retry_submitted``; one superseded any other way has no continuation. ``slots`` are a
    checkpoint wait's auth interrupts, by which the run's card registers its retry when
    the wait awaits the other answers (3-2); empty for an input or retry wait."""

    wait_id: str
    target_kind: str
    status: str
    continuation: str | None = None
    last_outcome: str | None = None
    source_run_id: str | None = None
    input_id: str | None = None
    continuation_run_id: str | None = None
    requirements: list[dict[str, Any]] = Field(default_factory=list)
    check_requested: bool = False
    slots: list[SnapshotConnectionWaitSlot] = Field(default_factory=list)


type PublicMessage = Annotated[
    UserMessage | AssistantMessage | ToolMessage | ActivityMessage, Field(discriminator="role")
]


class AgUiSnapshot(_SnapshotModel):
    thread_id: str
    protocol_version: Literal["1.0"] = "1.0"
    projection_version: Literal["1"] = "1"
    output_policy_version: str | None = Field(default=None, exclude_if=lambda value: value is None)
    checkpoint_id: str | None = None
    active_tip_message_id: str | None = None
    run_id: str | None = None
    run_status: str | None = None
    selected_physical_run_id: str | None = None
    latest_physical_run_id: str | None = None
    active_run_id: str | None = None
    physical_run_id: str | None = None
    interrupt_run_id: str | None = None
    physical_interrupt_run_id: str | None = None
    input_id: str | None = None
    input_status: str | None = None
    input_revision: int | None = None
    queue_status: str | None = None
    position: int | None = None
    failed_physical_run_id: str | None = None
    error_code: str | None = None
    connection: dict[str, Any] | None = Field(default=None, exclude_if=lambda value: value is None)
    connection_waits: list[SnapshotConnectionWait] = Field(
        default_factory=list, exclude_if=lambda value: not value
    )
    partial_output: PartialOutput | None = None
    messages: list[PublicMessage] = Field(default_factory=list)
    message_links: list[AgUiSnapshotMessageLink] = Field(default_factory=list)
    interrupts: list[Interrupt] = Field(default_factory=list)
    approval_decisions: list[AgUiApprovalDecision] = Field(default_factory=list)
    subagents: list[SnapshotSubagent] = Field(default_factory=list)
    todos: list[SnapshotTodo] = Field(default_factory=list)
    cursor: str | None = None
    display: MessagesEnvelope | None = Field(default=None, exclude_if=lambda value: value is None)


class AgUiTurnDelta(_SnapshotModel):
    after_checkpoint_id: str
    turn: AgUiSnapshot


class AgUiHistoryPage(_SnapshotModel):
    history: AgUiSnapshot
    before: str | None = None
    older_cursor: str | None = None
    older_tip_message_id: str | None = None
