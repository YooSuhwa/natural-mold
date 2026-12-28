from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any

from pydantic import BaseModel, ConfigDict, Field, field_validator

from app.agent_runtime.identity import AGENT_IDENTITY_PER_USER, validate_identity_mode
from app.agent_runtime.runtime_policy import RuntimePolicySnapshotSource, RuntimePolicyV1
from app.schemas.skill import SkillBrief as SkillBrief

MAX_OPENER_QUESTIONS = 12
OPENER_QUESTION_MAX_LENGTH = 200


def _validate_opener_questions(v: list[str] | None) -> list[str] | None:
    """Shared validator for opener_questions.

    - 리스트 길이 ≤ 12
    - 각 항목은 strip 후 1~200자
    """
    if v is None:
        return v
    if len(v) > MAX_OPENER_QUESTIONS:
        raise ValueError(f"opener_questions can have at most {MAX_OPENER_QUESTIONS} items")
    cleaned: list[str] = []
    for idx, item in enumerate(v):
        if not isinstance(item, str):
            raise ValueError(f"opener_questions[{idx}] must be a string")
        stripped = item.strip()
        if not stripped:
            raise ValueError(f"opener_questions[{idx}] must not be empty")
        if len(stripped) > OPENER_QUESTION_MAX_LENGTH:
            raise ValueError(f"opener_questions[{idx}] must be ≤{OPENER_QUESTION_MAX_LENGTH} chars")
        cleaned.append(stripped)
    return cleaned


class MiddlewareConfigEntry(BaseModel):
    """Per-agent middleware configuration."""

    type: str
    params: dict[str, Any] = {}


def _validate_sub_agent_ids(v: list[uuid.UUID] | None) -> list[uuid.UUID] | None:
    """Reject duplicates. 자기참조는 path id가 없는 schema 단계에서 차단 불가 →
    service 레이어에서 추가 검증."""
    if v is None:
        return v
    seen: set[uuid.UUID] = set()
    for sid in v:
        if sid in seen:
            raise ValueError(f"sub_agent_ids contains duplicate: {sid}")
        seen.add(sid)
    return v


class AgentCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str
    description: str | None = None
    system_prompt: str
    model_id: uuid.UUID
    tool_ids: list[uuid.UUID] = []
    mcp_tool_ids: list[uuid.UUID] = []
    pinned_tool_ids: list[uuid.UUID] = Field(default_factory=list)
    pinned_mcp_tool_ids: list[uuid.UUID] = Field(default_factory=list)
    skill_ids: list[uuid.UUID] = []
    sub_agent_ids: list[uuid.UUID] = Field(default_factory=list)
    middleware_configs: list[MiddlewareConfigEntry] = []
    template_id: uuid.UUID | None = None
    model_params: dict[str, Any] | None = None
    opener_questions: list[str] | None = None
    model_fallback_ids: list[uuid.UUID] | None = None
    identity_mode: str = AGENT_IDENTITY_PER_USER
    runtime_policy: RuntimePolicyV1 | None = None

    @field_validator("opener_questions")
    @classmethod
    def _validate_opener_questions(cls, v: list[str] | None) -> list[str] | None:
        return _validate_opener_questions(v)

    @field_validator("sub_agent_ids")
    @classmethod
    def _validate_sub_agent_ids(cls, v: list[uuid.UUID]) -> list[uuid.UUID]:
        cleaned = _validate_sub_agent_ids(v)
        return cleaned if cleaned is not None else []

    @field_validator("identity_mode")
    @classmethod
    def _validate_identity_mode(cls, v: str) -> str:
        return validate_identity_mode(v)


class AgentUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str | None = None
    description: str | None = None
    system_prompt: str | None = None
    model_id: uuid.UUID | None = None
    llm_credential_id: uuid.UUID | None = None
    tool_ids: list[uuid.UUID] | None = None
    mcp_tool_ids: list[uuid.UUID] | None = None
    pinned_tool_ids: list[uuid.UUID] | None = None
    pinned_mcp_tool_ids: list[uuid.UUID] | None = None
    skill_ids: list[uuid.UUID] | None = None
    sub_agent_ids: list[uuid.UUID] | None = None
    middleware_configs: list[MiddlewareConfigEntry] | None = None
    is_favorite: bool | None = None
    model_params: dict[str, Any] | None = None
    opener_questions: list[str] | None = None
    model_fallback_ids: list[uuid.UUID] | None = None
    identity_mode: str | None = None
    runtime_policy: RuntimePolicyV1 | None = None
    confirm_delegation: bool = False
    reattach_ids: list[uuid.UUID] | None = None
    required_link_ids: list[uuid.UUID] | None = None
    shown_link_ids: list[uuid.UUID] | None = None
    """The links the answer being edited showed; one it did not show is never let go of."""
    remove_hidden_links: bool = False
    """The owner lets go of the links the answer only counted (``hidden_links``)."""

    @field_validator("opener_questions")
    @classmethod
    def _validate_opener_questions(cls, v: list[str] | None) -> list[str] | None:
        return _validate_opener_questions(v)

    @field_validator("sub_agent_ids")
    @classmethod
    def _validate_sub_agent_ids(cls, v: list[uuid.UUID] | None) -> list[uuid.UUID] | None:
        return _validate_sub_agent_ids(v)

    @field_validator("identity_mode")
    @classmethod
    def _validate_identity_mode(cls, v: str | None) -> str | None:
        return validate_identity_mode(v) if v is not None else None


class ModelBrief(BaseModel):
    id: uuid.UUID
    display_name: str
    context_window: int | None = None

    model_config = {"from_attributes": True}


class ToolBrief(BaseModel):
    pinned: bool = Field(default=False, exclude_if=lambda value: not value)
    call_name: str | None = None
    id: uuid.UUID
    name: str
    icon_id: str | None = None

    model_config = {"from_attributes": True}


class McpToolBrief(BaseModel):
    """Per-server MCP tool reference for agent responses."""

    call_name: str | None = None

    id: uuid.UUID
    name: str
    pinned: bool = Field(default=False, exclude_if=lambda value: not value)
    unsupported_stdio: bool = Field(default=False, exclude_if=lambda value: not value)
    server_id: uuid.UUID
    server_name: str | None = None

    model_config = {"from_attributes": True}


class AgentBrief(BaseModel):
    """가벼운 에이전트 카드용 표현 (서브에이전트 목록 등)."""

    id: uuid.UUID
    name: str
    description: str | None = None
    image_url: str | None = None

    model_config = {"from_attributes": True}


class AgentSummaryResponse(BaseModel):
    """Dashboard/sidebar card payload without eager-loaded nested resources."""

    id: uuid.UUID
    name: str
    description: str | None = None
    status: str
    is_favorite: bool = False
    image_url: str | None = None
    model_display_name: str | None = None
    tool_count: int = 0
    fallback_count: int = 0
    created_at: datetime
    updated_at: datetime
    last_used_at: datetime | None = None
    unread_count: int = 0


class AgentResponse(BaseModel):
    id: uuid.UUID
    runtime_name: str
    identity_mode: str
    name: str
    description: str | None
    system_prompt: str
    model: ModelBrief | None = None
    llm_credential_id: uuid.UUID | None = None
    can_manage_model_connection: bool = False
    tools: list[ToolBrief]
    mcp_tools: list[McpToolBrief] = Field(default_factory=list)
    skills: list[SkillBrief] = []
    sub_agents: list[AgentBrief] = Field(default_factory=list)
    middleware_configs: list[dict[str, Any]] = []
    runtime_policy: RuntimePolicyV1 | None = None
    runtime_policy_effective: RuntimePolicyV1
    runtime_policy_source: RuntimePolicySnapshotSource
    status: str
    is_favorite: bool = False
    model_params: dict[str, Any] | None = None
    opener_questions: list[str] | None = None
    model_fallback_ids: list[uuid.UUID] = Field(default_factory=list)
    image_url: str | None = None
    image_source: str | None = None
    image_appearance_version: int | None = None
    image_capture_version: int | None = None
    template_id: uuid.UUID | None
    created_at: datetime
    updated_at: datetime
    last_used_at: datetime | None = None
    unread_count: int = 0
    required_link_ids: list[uuid.UUID] = Field(default_factory=list)
    tool_manifest_prompt_active: bool = False
    """``tool_manifest_prompt_enabled``: runs attach the tool information block (4-3)."""

    model_config = {"from_attributes": True}


class ToolManifestPreview(BaseModel):
    """``GET /api/agents/{id}/tool-manifest-preview`` (4-4): the block, ``""`` for none."""

    prompt: str


class AgentImageUploadResponse(BaseModel):
    image_url: str | None
    image_source: str
    image_appearance_version: int
    image_capture_version: int
    image_etag: str
    previous_image_etag: str
    updated_at: datetime
    previous_updated_at: datetime
