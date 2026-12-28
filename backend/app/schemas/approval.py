"""Approval inbox shapes (feature plan v2 순번 13, 17.2)."""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator


class ApprovalAction(BaseModel):
    registered_tool: bool = Field(default=False, exclude_if=lambda value: not value)
    tool_label: str | None = Field(default=None, exclude_if=lambda value: value is None)
    account_label: str | None = Field(default=None, exclude_if=lambda value: value is None)
    destination: str | None = Field(default=None, exclude_if=lambda value: value is None)
    approval_reason: str | None = Field(default=None, exclude_if=lambda value: value is None)
    cost_required: bool = Field(default=False, exclude_if=lambda value: not value)
    cost_preview: dict[str, Any] | None = Field(
        default=None, exclude_if=lambda value: value is None
    )
    name: str
    args: Any = None
    description: str | None = None
    allowed_decisions: list[str] = Field(default_factory=list)


class ApprovalView(BaseModel):
    """What the decider needs to decide; never the conversation itself."""

    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    status: str
    source: str
    agent_id: uuid.UUID | None
    agent_name: str
    kind: str = "tool"
    conversation_id: uuid.UUID | None
    room_id: uuid.UUID | None = None
    assignment_id: uuid.UUID | None = None
    workflow_run_id: uuid.UUID | None = None
    resource_type: str | None = None
    resource_id: uuid.UUID | None = None
    trigger_id: uuid.UUID | None
    actions: list[ApprovalAction]
    attempt: int
    policy_version: int | None
    channel: str | None
    reason: str | None
    created_at: datetime
    expires_at: datetime
    decided_at: datetime | None


class ApprovalPage(BaseModel):
    items: list[ApprovalView]


class PendingCount(BaseModel):
    count: int


class EditedAction(BaseModel):
    model_config = ConfigDict(extra="forbid")

    args: dict[str, Any]


class InboxDecision(BaseModel):
    model_config = ConfigDict(extra="forbid")

    type: Literal["approve", "edit", "reject"]
    edited_action: EditedAction | None = None
    decision_digest: str | None = Field(default=None, pattern="^[0-9a-f]{64}$")
    message: str | None = Field(default=None, max_length=2000)

    @model_validator(mode="after")
    def _edit_has_args(self) -> InboxDecision:
        if (self.type == "edit") != (self.edited_action is not None):
            raise ValueError("edited_action goes with an edit decision only")
        return self


class InboxDecisionRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    decisions: list[InboxDecision] = Field(min_length=1, max_length=20)


class RunStatusView(BaseModel):
    """One run in the run status tab (17.2): no way into another person's conversation."""

    model_config = ConfigDict(from_attributes=True)

    run_id: uuid.UUID
    state: Literal["running", "waiting", "failed"]
    status: str
    agent_id: uuid.UUID | None
    agent_name: str
    source: str | None
    mine: bool
    conversation_id: uuid.UUID | None
    error_code: str | None
    created_at: datetime
    completed_at: datetime | None


class RunStatusPage(BaseModel):
    items: list[RunStatusView]


RegistrationState = Literal["approved", "pending", "rejected"]


class RegistrationRequestView(BaseModel):
    """The last request for a tool or MCP server's registration (tool-governance-plan 3.7)."""

    id: uuid.UUID
    status: str
    reason: str | None = None
    requested_at: datetime
    decided_at: datetime | None = None


class RegistrationStatus(BaseModel):
    """Whether a tool or MCP server may be used, as its registrant sees it."""

    state: RegistrationState
    can_request: bool
    administrators_review_tools: bool = False
    request: RegistrationRequestView | None = None
