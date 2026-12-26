from __future__ import annotations

import uuid
from datetime import UTC, datetime
from decimal import Decimal
from enum import StrEnum
from typing import Annotated, Literal

from pydantic import (
    AwareDatetime,
    BaseModel,
    BeforeValidator,
    ConfigDict,
    Field,
    StrictBool,
    StrictInt,
    field_validator,
    model_validator,
)
from pydantic_core import PydanticCustomError

from app.agent_runtime.skill_builder.eval_limits import MAX_SKILL_EVAL_CASES
from app.exceptions import AppError
from app.schemas.skill_builder import JsonValue
from app.services.skill_evaluation_case_limits import (
    SkillEvaluationCaseSizeError,
    validate_evaluation_case_sizes,
)

type EvaluationKind = Literal["answer", "agent"]
type EvaluationModelRole = Literal["text_primary", "text_fallback"]
type EvaluationArm = Literal["with_skill", "without_skill"]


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


class _Estimate(BaseModel):
    model_config = ConfigDict(frozen=True)

    case_count: int = Field(..., ge=0)
    model_call_count: int = Field(..., ge=0)
    estimated_seconds: int = Field(..., ge=0)
    timeout_seconds: int = Field(..., ge=1)
    estimated_tokens_in: int = Field(default=0, ge=0)
    estimated_tokens_out: int = Field(default=0, ge=0)
    estimated_cost_usd: float = Field(..., ge=0)
    uses_baseline_comparison: bool


class SkillEvaluationRunEstimate(_Estimate):
    quote_id: str | None = None
    expires_at: datetime | None = None
    rate_version: str | None = None
    revision_id: str | None = None
    max_model_calls: int | None = None
    maximum_usd: str | None = None
    provider: str | None = None
    runner_model: str | None = None
    call_timeout_seconds: int | None = Field(default=None, ge=1)
    pricing_available: bool = False

    @model_validator(mode="before")
    @classmethod
    def require_answer_quote(cls, data: object) -> object:
        if isinstance(data, dict) and data.get("kind", "answer") != "answer":
            raise ValueError("Expected an answer evaluation quote")
        return data


class SkillAgentEvaluationSlotModel(BaseModel):
    provider: str
    model_name: str


class SkillAgentEvaluationSlotModels(BaseModel):
    agent: SkillAgentEvaluationSlotModel
    grade: SkillAgentEvaluationSlotModel | None = Field(
        None, exclude_if=lambda value: value is None
    )


class SkillAgentEvaluationRunEstimate(_Estimate):
    quote_id: str = Field(min_length=1)
    expires_at: AwareDatetime
    rate_version: str = Field(min_length=1)
    revision_id: str = Field(min_length=1)
    max_model_calls: int = Field(ge=1, le=360)
    maximum_usd: str = Field(pattern=r"^(0|[1-9][0-9]{0,11})\.[0-9]{8}$")
    provider: str = Field(min_length=1)
    runner_model: str = Field(min_length=1)
    call_timeout_seconds: int = Field(ge=1)
    pricing_available: Literal[True] = True
    kind: Literal["agent"] = "agent"
    case_indexes: list[int]
    max_trials: int = Field(ge=1, le=30)
    max_steps: Literal[10] = 10
    trial_timeout_seconds: int = Field(ge=1, le=600)
    requires_command_consent: Literal[True] = True
    slot_models: SkillAgentEvaluationSlotModels

    @model_validator(mode="after")
    def require_matching_runner(self):
        agent = self.slot_models.agent
        if (self.provider, self.runner_model) != (agent.provider, agent.model_name):
            raise ValueError("Evaluation quote and execution slot must use the same model")
        return self


class SkillAgentEvaluationAvailability(BaseModel):
    available: bool
    reason_code: str | None
    grader_model_id: EvaluationModelRole
    runner_model_id: EvaluationModelRole | None = None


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


def _invalid_options() -> AppError:
    return AppError("invalid_agent_options", "실제 실행 평가의 설정을 확인해 주세요.", 422)


class SkillEvaluationEstimateRequest(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    kind: Literal["answer"] = "answer"
    version: Literal[1, 2] = 1
    repeats: int = Field(1, ge=1, le=5, strict=True)
    trigger_only: StrictBool = False
    trigger_enabled: StrictBool = False
    generate_cases: StrictBool = False
    grader_model_id: EvaluationModelRole = "text_primary"
    baseline_comparison: StrictBool = True

    @model_validator(mode="before")
    @classmethod
    def check_answer_options(cls, data: object) -> object:
        if (
            isinstance(data, dict)
            and data.get("kind", "answer") == "answer"
            and {"case_indexes", "command_consent", "runner_model_id"} & data.keys()
        ):
            raise _invalid_options()
        return data


class _EvaluationConsent(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    paid_consent: StrictBool = False
    external_consent: StrictBool = False
    quote_id: str | None = None
    expires_at: AwareDatetime | None = None
    budget_usd: Decimal | None = Field(None, ge=0, max_digits=20, decimal_places=8)


class SkillEvaluationRunCreateRequest(SkillEvaluationEstimateRequest, _EvaluationConsent):
    pass


def _invalid_case_indexes() -> AppError:
    return AppError(
        "invalid_case_indexes", "평가할 사례를 중복 없이 1개에서 5개까지 선택해 주세요.", 422
    )


class SkillAgentEvaluationEstimateRequest(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    kind: Literal["agent"]
    version: Literal[2]
    case_indexes: list[StrictInt] = Field(min_length=1, max_length=5)
    repeats: int = Field(1, ge=1, le=3, strict=True)
    baseline_comparison: StrictBool = True
    grader_model_id: EvaluationModelRole = "text_primary"
    runner_model_id: EvaluationModelRole | None = None

    @model_validator(mode="before")
    @classmethod
    def check_options(cls, data: object) -> object:
        if not isinstance(data, dict) or data.get("kind") != "agent":
            return data
        repeats = data.get("repeats", 1)
        if (
            {"generate_cases", "trigger_only", "trigger_enabled"} & data.keys()
            or type(data.get("version")) is not int
            or data["version"] != 2
            or (type(repeats) is int and not 1 <= repeats <= 3)
            or ("runner_model_id" in data and data["runner_model_id"] is None)
        ):
            raise _invalid_options()
        indexes = data.get("case_indexes")
        if indexes is None:
            raise _invalid_case_indexes()
        if not isinstance(indexes, list) or any(type(i) is not int for i in indexes):
            return data
        if (
            not 1 <= len(indexes) <= 5
            or any(not 0 <= i < MAX_SKILL_EVAL_CASES for i in indexes)
            or len(set(indexes)) != len(indexes)
        ):
            raise _invalid_case_indexes()
        return {**data, "case_indexes": sorted(indexes)}

    def check_case_count(self, case_count: int) -> None:
        if any(i >= case_count for i in self.case_indexes):
            raise _invalid_case_indexes()

    @property
    def execution_role(self) -> EvaluationModelRole:
        return self.runner_model_id or self.grader_model_id


class SkillAgentEvaluationRunCreateRequest(SkillAgentEvaluationEstimateRequest, _EvaluationConsent):
    command_consent: StrictBool = False


def _estimate_request(data: object) -> object:
    if not isinstance(data, dict):
        return data
    if data.get("kind") == "agent":
        return SkillAgentEvaluationEstimateRequest.model_validate(data)
    return SkillEvaluationEstimateRequest.model_validate(data)


def _run_request(data: object) -> object:
    if not isinstance(data, dict):
        return data
    if data.get("kind") == "agent":
        return SkillAgentEvaluationRunCreateRequest.model_validate(data)
    return SkillEvaluationRunCreateRequest.model_validate(data)


EstimateRequest = Annotated[
    SkillEvaluationEstimateRequest | SkillAgentEvaluationEstimateRequest | None,
    BeforeValidator(_estimate_request),
]
RunRequest = Annotated[
    SkillEvaluationRunCreateRequest | SkillAgentEvaluationRunCreateRequest | None,
    BeforeValidator(_run_request),
]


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


class _EvaluationRunResponse(BaseModel):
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


class SkillEvaluationRunResponse(_EvaluationRunResponse):
    kind: Literal["answer"] = "answer"
    reasons_expire_at: AwareDatetime | None = None


def _as_utc(value: datetime | None) -> datetime | None:
    if value is None:
        return None
    return value.replace(tzinfo=UTC) if value.tzinfo is None else value.astimezone(UTC)


class SkillAgentEvaluationRunResponse(_EvaluationRunResponse):
    kind: Literal["agent"] = "agent"
    case_indexes: list[int]
    repeats: int
    baseline_comparison: bool
    max_trials: int
    completed_trials: int
    unmeasured_trials: int
    reason_code: str | None

    _timestamps = field_validator(
        "started_at", "completed_at", "created_at", "updated_at", "cancellation_requested_at"
    )(_as_utc)


RunResponse = SkillEvaluationRunResponse | SkillAgentEvaluationRunResponse
EstimateResponse = SkillAgentEvaluationRunEstimate | SkillEvaluationRunEstimate


class SkillEvaluationReason(BaseModel):
    case_index: int
    repeat_index: int
    arm: EvaluationArm
    reason: str


class SkillEvaluationTrialScores(BaseModel):
    skill_execution: float | None = None
    skill_efficiency: float | None = None
    security: float | None = None
    activation: float | None = Field(None, exclude_if=lambda value: value is None)
    script_execution: float | None = Field(None, exclude_if=lambda value: value is None)
    workflow_order: float | None = Field(None, exclude_if=lambda value: value is None)
    error_recovery: float | None = Field(None, exclude_if=lambda value: value is None)


class SkillEvaluationTrialCheck(BaseModel):
    check_index: int
    passed: StrictBool | None
    applicable: StrictBool


class SkillEvaluationTrialSummary(BaseModel):
    model_config = ConfigDict(from_attributes=True, frozen=True)

    id: uuid.UUID
    run_id: uuid.UUID
    case_index: int
    repeat_index: int
    arm: EvaluationArm
    status: Literal["running", "completed", "failed", "unmeasured"]
    reason_code: str | None
    passed: bool | None
    scores: SkillEvaluationTrialScores | None
    checks: list[SkillEvaluationTrialCheck] | None
    goal_met: Literal[0, 1] | None = None
    tokens_in: int | None
    tokens_out: int | None
    cost_usd: str | None
    model_calls: int | None
    command_count: int | None
    duration_ms: int | None
    record_status: Literal["available", "unavailable", "expired"] = "unavailable"
    created_at: datetime
    completed_at: datetime | None

    _timestamps = field_validator("created_at", "completed_at")(_as_utc)

    @field_validator("cost_usd", mode="before")
    @classmethod
    def format_cost(cls, cost: Decimal | str | None) -> str | None:
        return format(cost, ".8f") if isinstance(cost, Decimal) else cost


class SkillEvaluationOutputFile(BaseModel):
    name: str
    size_bytes: int
    sha256: str = Field(pattern=r"^[0-9a-f]{64}$")


class SkillEvaluationTrialDetail(SkillEvaluationTrialSummary):
    record: dict[str, JsonValue] | None
    files: list[SkillEvaluationOutputFile] | None
    grade: dict[str, JsonValue] | None

    @model_validator(mode="after")
    def ensure_expired_payload_removed(self):
        if self.record_status == "expired" and any(
            item is not None for item in (self.record, self.files, self.grade)
        ):
            raise ValueError("Expired trial cannot include recorded data")
        return self


class SkillEvaluationSetResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True, frozen=True)

    id: uuid.UUID
    skill_id: uuid.UUID
    name: str
    description: str | None = None
    source_kind: str
    evals: list[JsonValue]
    expectations_schema_version: int
    latest_visible_id: uuid.UUID | None = None
    latest_run: SkillEvaluationRunResponse | None = None
    latest_agent_run: SkillAgentEvaluationRunResponse | None = None
    created_at: datetime
    updated_at: datetime
