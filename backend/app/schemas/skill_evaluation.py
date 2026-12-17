from __future__ import annotations

import uuid
from datetime import datetime
from decimal import Decimal
from enum import StrEnum
from typing import Literal

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, StrictBool, field_validator
from pydantic_core import PydanticCustomError

from app.agent_runtime.skill_builder.eval_limits import MAX_SKILL_EVAL_CASES
from app.schemas.skill_builder import JsonValue
from app.services.skill_evaluation_case_limits import (
    SkillEvaluationCaseSizeError,
    validate_evaluation_case_sizes,
)


class SkillEvaluationRunStatus(StrEnum):
    QUEUED = "queued"
    RUNNING = "running"
    GRADING = "grading"
    COMPLETED = "completed"
    FAILED = "failed"
    CANCELLED = "cancelled"


class SkillEvaluationSetCreate(BaseModel):
    model_config = ConfigDict(frozen=True)

    name: str = Field(..., min_length=1, max_length=160)
    description: str | None = None
    evals: list[JsonValue] = Field(..., min_length=1, max_length=MAX_SKILL_EVAL_CASES)

    @field_validator("evals")
    @classmethod
    def validate_eval_case_sizes(cls, value: list[JsonValue]) -> list[JsonValue]:
        return _bounded_eval_cases(value)


class SkillEvaluationSetUpdate(BaseModel):
    model_config = ConfigDict(frozen=True)

    name: str | None = Field(default=None, min_length=1, max_length=160)
    description: str | None = None
    evals: list[JsonValue] | None = Field(
        default=None,
        min_length=1,
        max_length=MAX_SKILL_EVAL_CASES,
    )

    @field_validator("evals")
    @classmethod
    def validate_eval_case_sizes(cls, value: list[JsonValue] | None) -> list[JsonValue] | None:
        if value is None:
            return None
        return _bounded_eval_cases(value)


def _bounded_eval_cases(value: list[JsonValue]) -> list[JsonValue]:
    try:
        validate_evaluation_case_sizes(value)
    except SkillEvaluationCaseSizeError as exc:
        raise PydanticCustomError(
            "skill_eval_case_too_large",
            "Evaluation case exceeds size limits: {reason}",
            {"reason": str(exc)},
        ) from exc
    return value


class SkillEvaluationRunEstimate(BaseModel):
    model_config = ConfigDict(frozen=True)

    case_count: int = Field(..., ge=0)
    quote_id: str | None = None
    expires_at: datetime | None = None
    rate_version: str | None = None
    revision_id: str | None = None
    max_model_calls: int | None = None
    maximum_usd: str | None = None
    provider: str | None = None
    model_call_count: int = Field(..., ge=0)
    estimated_seconds: int = Field(..., ge=0)
    timeout_seconds: int = Field(..., ge=1)
    call_timeout_seconds: int | None = Field(default=None, ge=1)
    estimated_tokens_in: int = Field(default=0, ge=0)
    estimated_tokens_out: int = Field(default=0, ge=0)
    estimated_cost_usd: float = Field(..., ge=0)
    pricing_available: bool = False
    runner_model: str | None = None
    uses_baseline_comparison: bool


class SkillEvaluationVersionStatsResponse(BaseModel):
    model_config = ConfigDict(frozen=True)

    skill_version: str | None = None
    content_hash: str | None = None
    run_count: int = Field(..., ge=0)
    latest_pass_rate: float | None = None
    avg_pass_rate: float | None = None
    latest_pass_rate_delta: float | None = None
    latest_measured: bool = False
    comparison_digest: str | None = None
    first_run_at: datetime
    last_run_at: datetime


class SkillEvaluationRunCreateRequest(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")
    version: Literal[1, 2] = 1
    repeats: int = Field(1, ge=1, le=5, strict=True)
    trigger_only: StrictBool = False
    trigger_enabled: StrictBool = False
    generate_cases: StrictBool = False
    grader_model_id: Literal["text_primary", "text_fallback"] = "text_primary"
    paid_consent: StrictBool = False
    external_consent: StrictBool = False
    quote_id: str | None = None
    expires_at: AwareDatetime | None = None
    budget_usd: Decimal | None = Field(None, ge=0, max_digits=20, decimal_places=8)
    baseline_comparison: StrictBool = True


class SkillEvaluationRunCancelRequest(BaseModel):
    model_config = ConfigDict(frozen=True)

    reason: str = Field(default="user", max_length=120)


class SkillEvaluationPrepareRequest(BaseModel):
    model_config = ConfigDict(frozen=True)

    allow_llm_generation: bool = False
    force: bool = False


class SkillEvaluationPrepareResponse(BaseModel):
    model_config = ConfigDict(frozen=True)

    status: str
    evaluation_set_id: uuid.UUID | None = None
    source_kind: str
    case_count: int = Field(..., ge=0)
    payload_hash: str | None = None
    reason: str | None = None


class SkillEvaluationRunResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True, frozen=True)

    id: uuid.UUID
    skill_id: uuid.UUID
    evaluation_set_id: uuid.UUID
    status: SkillEvaluationRunStatus
    skill_version: str | None = None
    skill_content_hash: str | None = None
    runner_model: str | None = None
    summary: dict[str, JsonValue] | None = None
    benchmark: dict[str, JsonValue] | None = None
    usage: dict[str, JsonValue] | None = None
    case_results: list[JsonValue] | None = None
    error_message: str | None = None
    cancellation_requested_at: datetime | None = None
    cancellation_reason: str | None = None
    started_at: datetime | None = None
    completed_at: datetime | None = None
    created_at: datetime
    updated_at: datetime


class SkillEvaluationSetResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True, frozen=True)

    id: uuid.UUID
    skill_id: uuid.UUID
    name: str
    description: str | None = None
    source_kind: str
    evals: list[JsonValue]
    expectations_schema_version: int
    latest_run: SkillEvaluationRunResponse | None = None
    created_at: datetime
    updated_at: datetime
