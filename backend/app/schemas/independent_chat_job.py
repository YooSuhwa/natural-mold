from __future__ import annotations

from typing import Annotated, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, StringConstraints

from app.schemas.timestamp import UtcDatetime


class IndependentJobCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    request_id: UUID
    target_id: UUID
    instruction: Annotated[
        str, StringConstraints(strip_whitespace=True, min_length=1, max_length=16000)
    ]
    source_child_task_id: UUID | None = None


JobStatus = Literal[
    "queued",
    "running",
    "waiting_for_approval",
    "waiting_for_reply",
    "waiting_for_decision",
    "canceling",
    "canceled",
    "completed",
    "failed",
    "needs_review",
]


class IndependentJobOut(BaseModel):
    id: UUID
    parent_agent_id: UUID
    parent_conversation_id: UUID
    parent_run_id: UUID
    child_agent_id: UUID
    child_agent_name: str
    child_conversation_id: UUID
    child_run_id: UUID
    status: JobStatus
    reason_code: str | None = None
    origin: Literal["user", "agent"] = "user"
    model_name: str | None = None
    task_title: str | None = None
    created_at: UtcDatetime | None = None
    ended_at: UtcDatetime | None = None


class IndependentJobProgressOut(BaseModel):
    """What an expanded task card shows: the steps taken so far and the final answer."""

    job: IndependentJobOut
    steps: list[str] = Field(default_factory=list)
    step_count: int = 0
    answer: str | None = None


class IndependentTargetOut(BaseModel):
    id: UUID
    name: str


class IndependentJobsOut(BaseModel):
    enabled: bool
    parent_job: IndependentJobOut | None = None
    jobs: list[IndependentJobOut] = Field(default_factory=list)
    targets: list[IndependentTargetOut] = Field(default_factory=list)
