from __future__ import annotations

import uuid
from datetime import datetime
from typing import Annotated, Any, Literal

from pydantic import AfterValidator, BaseModel

from app.agent_runtime.stream_error_messages import stored_trigger_error

PublicTriggerError = Annotated[str | None, AfterValidator(stored_trigger_error)]


class TriggerCreate(BaseModel):
    name: str | None = None
    trigger_type: str
    schedule_config: dict[str, Any]
    input_message: str
    timezone: str | None = None
    conversation_policy: str | None = None
    target_conversation_id: uuid.UUID | None = None
    max_runs: int | None = None
    end_at: datetime | None = None
    auto_pause_after_failures: int | None = 10
    approval_policy: Literal["inbox", "blocked"] = "inbox"
    stop_condition: str | None = None


class TriggerUpdate(BaseModel):
    name: str | None = None
    trigger_type: str | None = None
    schedule_config: dict[str, Any] | None = None
    input_message: str | None = None
    timezone: str | None = None
    conversation_policy: str | None = None
    target_conversation_id: uuid.UUID | None = None
    status: str | None = None
    max_runs: int | None = None
    end_at: datetime | None = None
    auto_pause_after_failures: int | None = None
    approval_policy: Literal["inbox", "blocked"] | None = None
    stop_condition: str | None = None


class TriggerResponse(BaseModel):
    id: uuid.UUID
    agent_id: uuid.UUID
    name: str
    trigger_type: str
    schedule_config: dict[str, Any]
    input_message: str
    timezone: str
    conversation_policy: str
    schedule_conversation_id: uuid.UUID | None
    target_conversation_id: uuid.UUID | None
    status: str
    last_run_at: datetime | None
    next_run_at: datetime | None
    last_status: str | None
    last_error: PublicTriggerError
    run_count: int
    failure_count: int
    max_runs: int | None
    end_at: datetime | None
    auto_pause_after_failures: int | None
    approval_policy: str = "inbox"
    stop_condition: str | None = None
    stop_reason: str | None = None
    created_at: datetime
    updated_at: datetime
    agent_name: str | None = None
    schedule_conversation_title: str | None = None
    schedule_conversation_unread_count: int = 0

    model_config = {"from_attributes": True}


class TriggerRunResponse(BaseModel):
    id: uuid.UUID
    trigger_id: uuid.UUID | None
    agent_id: uuid.UUID | None
    trigger_name_snapshot: str
    conversation_run_id: uuid.UUID | None
    user_id: uuid.UUID
    conversation_id: uuid.UUID | None
    status: str
    source: str
    input_message: str
    error_message: PublicTriggerError
    reason_code: str | None = None
    output_preview: str | None
    stop_condition: str | None = None
    stop_reason: str | None = None
    duration_ms: int | None
    thread_id: str | None
    checkpoint_id: str | None
    trace_id: str | None
    identity_mode: str | None = None
    agent_runtime_name: str | None = None
    credential_subject_user_id: uuid.UUID | None = None
    started_at: datetime
    finished_at: datetime | None
    created_at: datetime

    model_config = {"from_attributes": True}


class TriggerPreview(BaseModel):
    minimum_minutes: int
    next_runs: list[datetime]


class TriggerSummaryResponse(BaseModel):
    total_unread: int
    active_count: int
