from datetime import UTC, datetime
from typing import Literal, Self
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from app.approvals.moldy_access import Mode, Preference
from app.schemas.builder import BuilderStatus
from app.schemas.conversation_run_steer import SteerText
from app.schemas.timestamp import UtcDatetime


class MainContext(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    main_conversation_id: UUID
    main_generation: int = Field(strict=True, ge=0)
    context_revision: int = Field(strict=True, ge=1)
    checkpoint_id: str | None = Field(min_length=1, max_length=64)


class HistoryRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    conversation_id: UUID
    main: MainContext
    kind: Literal["history", "history_range", "decisions", "timeline"]
    query: str = Field(max_length=120)
    focus: str | None = Field(default=None, min_length=1, max_length=120)
    cursor: str | None = Field(default=None, max_length=96)

    @model_validator(mode="after")
    def require_query_for_search(self) -> Self:
        if self.focus is not None and self.kind != "history_range":
            raise ValueError("앞뒤 대화에서만 검색어를 지정할 수 있어요.")
        if (self.kind == "timeline") != (self.query == ""):
            raise ValueError("대화 검색어를 확인해 주세요.")
        return self


class HistoryItem(BaseModel):
    model_config = ConfigDict(extra="forbid")
    ref: str
    role: Literal["user", "assistant"]
    seq: int
    at: str | None
    text: str
    partial: bool
    message_id: str
    revision: int | None = None
    current: bool | None = None


class HistoryPage(MainContext):
    execution_conversation_id: UUID
    items: list[HistoryItem]
    cursor: str | None = None


class PreviousExecution(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    conversation_id: UUID
    main: MainContext


class SessionRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    request_id: UUID
    mode: Literal["main", "separate"]
    initial_access: Preference | None = Field(default=None, exclude_if=lambda value: value is None)
    intent: Literal["send", "upload", "prepare_documents", "continue", "select_model"]
    previous: PreviousExecution | None = None
    expected_generation: int | None = Field(default=None, ge=0, strict=True)
    model_id: UUID | None = None
    reasoning: None = None
    expected_selection: str | None = Field(
        default=None, pattern=r"^[0-9a-f]{64}$", exclude_if=lambda value: value is None
    )


class DraftInfo(BaseModel):
    id: UUID
    created_at: UtcDatetime


class DraftText(DraftInfo):
    text: str


class DraftPage(BaseModel):
    items: list[DraftInfo]
    next_cursor: UUID | None


class AccessOption(BaseModel):
    enabled: bool
    reason: str | None = None


class AccessState(BaseModel):
    preferred: Preference
    effective: Mode
    model_busy: bool = Field(default=False, exclude_if=lambda v: not v)
    revision: str
    expires_at: UtcDatetime | None = None
    reason: str | None = None
    eligible_actions: list[str] = Field(default_factory=list)
    options: dict[str, AccessOption]


class AccessScope(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    conversation_id: UUID
    main: MainContext
    expected_revision: str = Field(pattern=r"^[0-9a-f]{64}$")


class AccessPreviewRequest(AccessScope):
    action_ids: list[str] = Field(min_length=1, max_length=1)


class AccessUpdate(AccessScope):
    request_id: UUID
    mode: Mode
    preview_id: UUID | None = None
    action_ids: list[str] = Field(default_factory=list, max_length=1)

    @model_validator(mode="after")
    def require_confirmed_selection(self) -> Self:
        if self.mode == "full":
            if not self.preview_id or not self.action_ids:
                raise ValueError("권한을 적용할 작업을 선택해 주세요.")
        elif self.model_fields_set & {"preview_id", "action_ids"}:
            raise ValueError("전체 액세스에서만 작업을 선택할 수 있어요.")
        return self


class AccessPreview(BaseModel):
    preview_id: UUID
    action_ids: list[str]
    preview_expires_at: UtcDatetime
    expires_at: UtcDatetime
    revision: str


class AccessResult(BaseModel):
    request_id: UUID
    access: AccessState


class Capabilities(BaseModel):
    access_v1: bool = False
    main_context_v1: bool = True
    composer_refs_v1: bool = True
    protected_text_actions: list[
        Literal["steer", "queue_edit", "apply", "promote", "work_update"]
    ] = Field(default_factory=list)


class Address(BaseModel):
    main_conversation_id: UUID | None = None
    main_generation: int = 0
    execution_conversation_id: UUID | None = None
    context_revision: int | None = None
    checkpoint_id: str | None = None
    capabilities: Capabilities = Field(default_factory=Capabilities)


class ModelChoice(BaseModel):
    id: UUID
    display_name: str
    context_window: int | None = Field(default=None, exclude_if=lambda value: value is None)


class DocumentSkill(BaseModel):
    format: Literal["docx", "pptx", "xlsx"]
    state: Literal[
        "linked", "pending", "inspecting", "review", "sandbox", "unavailable", "restricted"
    ]


class BuildArgs(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    instruction_ref: UUID


class BuildRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    request_id: UUID
    operation: Literal["agent.draft"]
    conversation_id: UUID
    main: MainContext
    typed_args: BuildArgs


class BuildView(BaseModel):
    work_id: UUID
    session_id: UUID
    agent_id: UUID | None
    status: BuilderStatus


class HomeStarters(BaseModel):
    recent: bool = False
    projects: bool = False
    pending: bool = False


class WorkProposal(BaseModel):
    kind: Literal["self", "delegate", "briefing", "monitor"]
    request_id: UUID
    source: UUID
    target_id: UUID | None = None
    name: str | None = None
    recurrence: Literal["daily", "weekdays"] | None = None
    local_time: str | None = None


class LinkRecipient(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    id: UUID
    revision: str = Field(min_length=1, max_length=80)


class SkillPair(BaseModel):
    recipient: LinkRecipient
    skill: LinkRecipient
    agent_name: str
    skill_name: str


class Home(Address):
    access: AccessState | None = Field(default=None, exclude_if=lambda value: value is None)
    skill_pair: SkillPair | None = Field(default=None, exclude_if=lambda v: v is None)
    proposal: WorkProposal | None = Field(default=None, exclude_if=lambda v: v is None)
    model_options: list[ModelChoice] = Field(
        default_factory=list, exclude_if=lambda value: not value
    )
    model_selection: str | None = Field(default=None, exclude_if=lambda value: value is None)
    handover_required: bool = Field(default=False, exclude_if=lambda value: not value)
    delegation_instruction_ref: UUID | None = None
    builder_instruction_ref: UUID | None = None
    builder: BuildView | None = None
    document_skills: list[DocumentSkill] = Field(default_factory=list)
    status: Literal["ready", "setup_required", "restricted"]
    agent_id: UUID | None = None
    models: list[ModelChoice] = Field(default_factory=list)
    unread_work_count: int = 0
    can_start_self_task: bool = False
    instruction_ref: UUID | None = None


class Session(Address):
    access_revision: str | None = Field(default=None, exclude_if=lambda value: value is None)
    agent_id: UUID
    conversation_id: UUID
    profile_revision: int
    url: str


class DelegationRef(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    target_id: UUID
    confirmation_id: UUID


class TaskArgs(BaseModel):
    delegation: DelegationRef | None = Field(default=None, exclude_if=lambda item: item is None)
    model_config = ConfigDict(extra="forbid", frozen=True)
    instruction_ref: UUID
    format: Literal["text"]
    resource_refs: list[UUID] = Field(default_factory=list, max_length=0)


class WorkRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    request_id: UUID
    conversation_id: UUID
    operation: Literal["task.start"]
    main: MainContext
    typed_args: TaskArgs


class StepView(BaseModel):
    step_id: UUID
    state: str
    original_run_id: UUID
    independent_job_id: UUID | None


class WorkView(BaseModel):
    created_at: UtcDatetime
    task_title: str | None = None
    reason_code: Literal["timeout", "quota_exceeded", "unavailable"] | None = None
    receipt_id: UUID | None = None
    instruction_revision: int | None = None
    waiting_for: Literal["serial", "capacity"] | None = None
    work_id: UUID
    revision: int
    operation: str
    state: str
    steps: list[StepView]
    allowed_actions: list[str]
    result_refs: list[UUID] = Field(default_factory=list)
    read_at: datetime | None = None
    summary_state: Literal["waiting", "running", "completed", "failed"] | None = None

    @field_validator("created_at")
    @classmethod
    def normalize_created_at(cls, value: datetime) -> datetime:
        return value.replace(tzinfo=UTC) if value.tzinfo is None else value.astimezone(UTC)


class WorkPage(BaseModel):
    items: list[WorkView]
    next_cursor: UUID | None = None


class WorkInputRef(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    run_id: UUID
    input_id: UUID
    revision: int = Field(strict=True, ge=1)


class WorkAction(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    action_id: UUID
    expected_revision: int = Field(strict=True, ge=1)
    step_id: UUID
    main: MainContext
    action: Literal["cancel", "update", "mark_read"]
    change_text: SteerText | None = None
    input_ref: WorkInputRef | None = None

    @model_validator(mode="after")
    def check_input(self) -> Self:
        supplied = self.model_fields_set & {"change_text", "input_ref"}
        if self.action != "update":
            if supplied:
                raise ValueError("only update can carry input")
        elif len(supplied) != 1 or (self.change_text is None and self.input_ref is None):
            raise ValueError("provide exactly one change or saved input")
        return self


CandidateKind = Literal["agent", "conversation", "skill", "tool", "mcp_tool", "room"]


class CandidateSearch(BaseModel):
    model_config = ConfigDict(extra="forbid")
    trigger: Literal["@", "/", "+"]
    query: str = Field(default="", max_length=120)
    kinds: list[CandidateKind] = Field(default_factory=list, max_length=6)
    conversation_id: UUID | None = None
    intent_hint: Literal["view"] | None = None
    cursor: str | None = Field(default=None, min_length=1, max_length=96)


class MoldyCandidate(BaseModel):
    id: UUID
    kind: CandidateKind
    label: str
    subtitle: str | None = None
    availability: Literal["available"] = "available"
    allowed_intents: list[Literal["view", "review_link"]] = Field(default_factory=lambda: ["view"])
    revision: str
    evidence_ref: UUID | None = None
    url: str


class CandidatePage(BaseModel):
    items: list[MoldyCandidate]
    next_cursor: str | None = None


class CalendarChoice(BaseModel):
    ref: str
    label: str


class BriefingPlan(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    credential_id: UUID
    calendar_ref: str = Field(pattern=r"^[0-9a-f]{64}$")
    timezone: str = Field(min_length=1, max_length=64)
    local_time: str = Field(pattern=r"^(?:[01][0-9]|2[0-3]):[0-5][0-9]$")
    recurrence: Literal["daily", "weekdays"]


class BriefingRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    main: MainContext
    conversation_id: UUID
    operation: Literal["list", "calendars", "preview", "confirm", "reject", "pause"]
    credential_id: UUID | None = None
    plan: BriefingPlan | None = None
    confirmation_id: UUID | None = None
    trigger_id: UUID | None = None
    revision: int | None = Field(None, strict=True, ge=1)
    request_id: UUID

    @model_validator(mode="after")
    def command(self) -> Self:
        target = {"trigger_id", "revision"} if self.trigger_id else set()
        accepted = {
            "calendars": {"credential_id"},
            "preview": {"plan"} | target,
            "confirm": {"plan", "confirmation_id"} | target,
            "reject": {"confirmation_id"},
            "pause": {"trigger_id", "revision"},
            "list": set(),
        }[self.operation]
        if self.model_fields_set - {
            "main",
            "conversation_id",
            "operation",
            "request_id",
        } != accepted or any(getattr(self, key) is None for key in accepted):
            raise ValueError("Invalid briefing command")
        return self


class BriefingStatus(BaseModel):
    reason: Literal["reconnect", "reconfirm", "unavailable", "late"] | None = None
    trigger_id: UUID
    plan: BriefingPlan
    revision: int
    active: bool
    next_at: str | None
    last_status: str | None
    result_ref: UUID | None
    summary: str | None


class BriefingResponse(BaseModel):
    calendars: list[CalendarChoice] = Field(default_factory=list)
    briefings: list[BriefingStatus] = Field(default_factory=list)
    confirmation_id: UUID | None = None
    next_at: str | None = None
    following_at: str | None = None
    expires_at: str | None = None
    account: str | None = None


class DelegationRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    request_id: UUID
    operation: Literal["review", "link", "reject"]
    conversation_id: UUID
    main: MainContext
    instruction_ref: UUID
    target_id: UUID
    confirmation_id: UUID | None = None

    @model_validator(mode="after")
    def command(self) -> Self:
        if (self.confirmation_id is None) != (self.operation == "review"):
            raise ValueError("Invalid delegation confirmation")
        return self


class DelegationView(BaseModel):
    instruction: str | None = None
    confirmation_id: UUID
    target_id: UUID
    name: str
    action: Literal["link", "delegate", "next_turn", "rejected"]


class LinkRequest(BaseModel):
    recipient: LinkRecipient | None = None
    build_work_id: UUID | None = None
    model_config = ConfigDict(extra="forbid", frozen=True)
    request_id: UUID
    conversation_id: UUID
    main: MainContext
    kind: Literal["skill", "mcp_tool"]
    target_id: UUID
    revision: str = Field(min_length=1, max_length=80)
    operation: Literal["review", "confirm", "reject"]
    confirmation_id: UUID | None = None

    @model_validator(mode="after")
    def match_card(self) -> Self:
        if self.recipient and (self.build_work_id or self.kind != "skill"):
            raise ValueError("Choose one existing agent for a skill")
        if self.build_work_id and self.kind != "skill":
            raise ValueError("Only skills can follow agent creation")
        if (self.operation == "review") != (self.confirmation_id is None):
            raise ValueError("review precedes the decision")
        return self


class LinkView(BaseModel):
    agent_id: UUID | None = Field(default=None, exclude_if=lambda value: value is None)
    agent_name: str | None = Field(default=None, exclude_if=lambda value: value is None)
    confirmation_id: UUID
    name: str
    source: str | None
    version: str
    state: Literal["connect", "disconnect", "connected", "disconnected", "rejected"]
