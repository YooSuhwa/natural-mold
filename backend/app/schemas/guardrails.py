"""Guardrail policy, templates and agent bindings (guardrail-minimum-plan.md §3.4)."""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Annotated, Any, Literal

from pydantic import BaseModel, ConfigDict, Field

PolicyMode = Literal["off", "open", "default", "enforced"]
RiskLevel = Literal["read_only", "write_internal", "external_mutation", "code_execution", "unknown"]
RiskAction = Literal["allow", "approval", "approval_relaxable", "block"]
BindingMode = Literal["inherit", "template", "off"]


class GuardrailRuleOut(BaseModel):
    id: str
    packs: list[str]
    stages: list[str]
    action: str
    entities: list[str] | None
    restore_for_tools: bool
    pseudonym_style: str


class GuardrailTemplateChoice(BaseModel):
    """A template a policy or an agent can point at."""

    ref: str
    name: str
    kind: Literal["builtin", "company"]
    version: int
    rules: list[GuardrailRuleOut]
    replace_warning_history: bool = False


class GuardrailPolicyOut(BaseModel):
    mode: PolicyMode
    default_template: str | None
    locked_rules: list[str]
    tool_risk: dict[RiskLevel, RiskAction]
    always_ask_tools: list[str] = Field(default_factory=list)
    saved: bool
    templates: list[GuardrailTemplateChoice]
    updated_at: datetime


class GuardrailPolicyUpdate(BaseModel):
    mode: PolicyMode
    default_template: str | None = Field(default=None, max_length=80)
    locked_rules: list[str] = Field(default_factory=list, max_length=40)
    tool_risk: dict[RiskLevel, RiskAction] | None = None
    always_ask_tools: list[Annotated[str, Field(min_length=1, max_length=128)]] | None = Field(
        default=None, max_length=200
    )


class GuardrailTemplateOut(BaseModel):
    id: uuid.UUID
    ref: str
    name: str
    description: str
    status: Literal["draft", "published", "archived"]
    draft_rules: list[dict[str, Any]]
    replace_warning_history: bool = False
    published_version: int | None
    updated_at: datetime


class GuardrailTemplateCreate(BaseModel):
    name: str = Field(min_length=1, max_length=80)
    description: str = Field(default="", max_length=500)
    copy_from: str | None = Field(default=None, max_length=80)
    rules: list[dict[str, Any]] | None = None
    replace_warning_history: bool | None = None


class GuardrailTemplateUpdate(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=80)
    description: str | None = Field(default=None, max_length=500)
    rules: list[dict[str, Any]] | None = None
    replace_warning_history: bool | None = None


class GuardrailTemplateVersionOut(BaseModel):
    """One published version; never changes after publishing."""

    version: int
    rules: list[GuardrailRuleOut]
    replace_warning_history: bool = False
    published_at: datetime
    published_by: uuid.UUID | None


class GuardrailTemplateRevert(BaseModel):
    """Publish an earlier version's rules again, as the next version."""

    version: int = Field(ge=1)


class GuardrailRuleOverride(BaseModel):
    enabled: bool = True
    action: Literal["block", "redact", "hash", "pseudonymize", "mask", "warn"] | None = None


class AgentGuardrailOut(BaseModel):
    mode: BindingMode
    template_ref: str | None
    rule_overrides: dict[str, GuardrailRuleOverride]
    policy_mode: PolicyMode
    policy_default_template: str | None
    locked_rules: list[str]
    tool_risk: dict[RiskLevel, RiskAction]
    effective: GuardrailTemplateChoice | None
    templates: list[GuardrailTemplateChoice]


class AgentGuardrailUpdate(BaseModel):
    mode: BindingMode
    template_ref: str | None = Field(default=None, max_length=80)
    rule_overrides: dict[str, GuardrailRuleOverride] = Field(default_factory=dict, max_length=40)


ApprovalModeName = Literal["always", "when", "never"]
ToolPolicyKind = Literal["mcp_server", "mcp_tool", "tool", "builtin", "skill", "agent", "provider"]


class ToolTierUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    risk_tier: int | None = Field(strict=True, ge=0, le=3)
    tool_fingerprint: str | None = Field(default=None, max_length=64)


class ToolTierOut(BaseModel):
    resource_key: str
    base_tier: int
    risk_tier: int | None
    effective_tier: int
    tool_fingerprint: str


class ToolPolicyUpdate(BaseModel):
    """Every field empty removes the policy (the tool follows its risk level again)."""

    max_calls_per_minute: int | None = Field(default=None, strict=True, gt=0, le=2_147_483_647)
    preapprove_tier3: bool = Field(default=False, strict=True)
    tool_fingerprint: str | None = Field(default=None, max_length=64)
    enabled: bool | None = None
    default_mode: ApprovalModeName | None = None
    allowed_modes: list[ApprovalModeName] | None = Field(default=None, min_length=1, max_length=3)
    rule: dict[str, Any] | None = None


class ToolPolicyOut(BaseModel):
    max_calls_per_minute: int | None = None
    preapprove_tier3: bool = False
    preapproval_stale: bool = False
    resource_key: str
    resource_name: str
    enabled: bool | None
    default_mode: ApprovalModeName | None
    allowed_modes: list[ApprovalModeName] | None
    rule: dict[str, Any] | None
    updated_at: datetime


class ToolPolicyWarning(BaseModel):
    code: Literal["risky_without_asking"]
    risk_level: str | None = None


class ToolPolicySaved(BaseModel):
    policy: ToolPolicyOut | None
    warnings: list[ToolPolicyWarning] = Field(default_factory=list)


class ToolPolicyTarget(BaseModel):
    """Something a policy can name: an MCP server, one of its tools, a tool, a built-in."""

    key: str
    name: str
    kind: ToolPolicyKind
    base_tier: int | None = None
    effective_tier: int | None = None
    risk_tier: int | None = None
    tool_fingerprint: str | None = None
    tier_editable: bool = False
    server_key: str | None = None
    source: str | None = None
    risk_level: str | None = None


class ToolPolicyListOut(BaseModel):
    policies: list[ToolPolicyOut]


class ToolPolicyImpactAgent(BaseModel):
    id: uuid.UUID
    name: str
    tool_key: str
    tool_name: str
    mode: ApprovalModeName
    reason: Literal["disabled", "mode_not_allowed"]


class ToolPolicyImpactOut(BaseModel):
    agents: list[ToolPolicyImpactAgent]
    total: int
    warnings: list[ToolPolicyWarning] = Field(default_factory=list)


RegistrationKind = Literal["mcp_server", "tool", "skill", "agent"]


class RegistrationRule(BaseModel):
    model_config = ConfigDict(extra="forbid")

    who: Literal["members", "granted"] = "members"
    review: Literal["off", "on"] = "off"
    member_sharing: Literal["shareable", "private"] = "shareable"


class RegistrationRuleOut(RegistrationRule):
    reviewable: bool


class RegistrationSettingsOut(BaseModel):
    kinds: dict[RegistrationKind, RegistrationRuleOut]
    saved: bool
    updated_at: datetime


class RegistrationSettingsUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    kinds: dict[RegistrationKind, RegistrationRule]
