"""Strict, versioned agent runtime-policy parsing and canonicalization.

This module defines the canonical persistence/API policy shape. Snapshotted
policies are enforced at the runtime graph's capability-specific build boundaries.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Annotated, Final, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from app.conditions import Condition

type JsonScalar = str | int | float | bool | None
type JsonValue = JsonScalar | list[JsonValue] | dict[str, JsonValue]
type JsonObject = dict[str, JsonValue]
type RuntimePolicySource = Literal["legacy_compat", "stored"]
type RuntimePolicySnapshotSource = Literal["legacy_compat", "stored", "server_owned"]


class FilesystemPolicyV1(BaseModel):
    """Filesystem capability selection persisted in RuntimePolicyV1."""

    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)

    mode: Literal["inspect", "artifact_write"] = "artifact_write"


class TodoPolicyV1(BaseModel):
    """Todo middleware selection persisted in RuntimePolicyV1."""

    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)

    enabled: bool = True


class SummarizationAutoPolicyV1(BaseModel):
    """Use Deep Agents' automatic summarization defaults."""

    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)

    mode: Literal["auto"] = "auto"


class SummarizationPresetPolicyV1(BaseModel):
    """Use the sole named summarization preset supported by policy v1."""

    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)

    mode: Literal["preset"]
    preset: Literal["balanced_context_v1"]


type SummarizationPolicyV1 = Annotated[
    SummarizationAutoPolicyV1 | SummarizationPresetPolicyV1,
    Field(discriminator="mode"),
]


ToolApprovalMode = Literal["ask_all", "auto"]
MAX_TOOL_APPROVAL_TOOLS: Final = 200
MAX_ASYNC_SUBAGENTS: Final = 50
_UUID_PATTERN: Final = r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$"


class ToolApprovalPathsV1(BaseModel):
    """The agent's mode per run path (approval-modes-plan Q3/Q4): ``ask_all`` keeps the
    risk-level defaults (today's behaviour); ``auto`` runs what the company cap allows."""

    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)

    chat: ToolApprovalMode = "ask_all"
    trigger: ToolApprovalMode = "ask_all"
    workflow: ToolApprovalMode = "ask_all"
    api: ToolApprovalMode = "ask_all"


class ToolApprovalToolV1(BaseModel):
    """One tool's setting: ``always`` ask, ``never`` ask (within the company cap), or ask
    ``when`` the rule over the call's arguments holds (``source`` is ``args``)."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    mode: Literal["always", "never", "when"]
    rule: Condition | None = None

    @model_validator(mode="after")
    def _rule_for_when(self) -> ToolApprovalToolV1:
        if (self.mode == "when") != (self.rule is not None):
            raise ValueError("a when setting has a rule, and only it")
        if self.rule is not None and any(c.source != "args" for c in self.rule.clauses):
            raise ValueError("a tool rule reads the call's args only")
        return self


class ToolApprovalPolicyV1(BaseModel):
    """The agent's tool approval settings (approval-modes-plan 3.3, Q1)."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    paths: ToolApprovalPathsV1 = Field(default_factory=ToolApprovalPathsV1)
    tools: Annotated[
        dict[Annotated[str, Field(min_length=1, max_length=128)], ToolApprovalToolV1],
        Field(max_length=MAX_TOOL_APPROVAL_TOOLS),
    ] = Field(default_factory=dict)

    @property
    def is_default(self) -> bool:
        return self.paths == ToolApprovalPathsV1() and not self.tools


class ReferencePolicyV1(BaseModel):
    """What the agent may look up on its own. Connected unless the agent's editor turns it
    off; whether it is available at all is the organization's and the user's setting."""

    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)

    past_conversations: bool = True
    # The agent may send a request to another conversation its user has with it. Off
    # unless the agent's editor connects it.
    # Stored only when on, so a policy from before the tool keeps its JSON and hash.
    conversation_messages: bool = Field(default=False, exclude_if=lambda value: value is False)

    @property
    def is_default(self) -> bool:
        return self.past_conversations and not self.conversation_messages


class AsyncSubagentV1(BaseModel):
    """How one connected subagent runs when the agent starts it in the background."""

    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)

    # The agent is given the result. Off: only a notification for the user is left.
    notify_parent: bool = True
    # A follow-up sent while the subagent works: taken at its next model call
    # (``enqueue``) or stops what it is doing and starts over with it (``interrupt``).
    update_strategy: Literal["enqueue", "interrupt"] = "enqueue"


class AsyncSubagentsPolicyV1(BaseModel):
    """The connected subagents the agent may start in the background, by agent id."""

    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)

    agents: Annotated[
        dict[Annotated[str, Field(pattern=_UUID_PATTERN)], AsyncSubagentV1],
        Field(max_length=MAX_ASYNC_SUBAGENTS),
    ] = Field(default_factory=dict)

    @property
    def is_default(self) -> bool:
        return not self.agents


class GoalsPolicyV1(BaseModel):
    """Whether a conversation with this agent may take a goal with completion criteria.

    On unless the agent's editor turns it off; whether goals exist at all is the company's
    and the organization's ``chat.goals``.
    """

    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)

    enabled: bool = True

    @property
    def is_default(self) -> bool:
        return self.enabled


class RuntimePolicyV1(BaseModel):
    """Strict persisted runtime behavior policy, discriminated by version."""

    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)

    version: Literal[1]
    filesystem: FilesystemPolicyV1 = Field(default_factory=FilesystemPolicyV1)
    todo: TodoPolicyV1 = Field(default_factory=TodoPolicyV1)
    summarization: SummarizationPolicyV1 = Field(default_factory=SummarizationAutoPolicyV1)
    # Stored only when set, so a policy without it keeps its canonical JSON and hash.
    tool_approval: ToolApprovalPolicyV1 | None = Field(
        default=None, exclude_if=lambda value: value is None or value.is_default
    )
    reference: ReferencePolicyV1 | None = Field(
        default=None, exclude_if=lambda value: value is None or value.is_default
    )
    async_subagents: AsyncSubagentsPolicyV1 | None = Field(
        default=None, exclude_if=lambda value: value is None or value.is_default
    )
    goals: GoalsPolicyV1 | None = Field(
        default=None, exclude_if=lambda value: value is None or value.is_default
    )

    @property
    def past_conversations(self) -> bool:
        return self.reference is None or self.reference.past_conversations

    @property
    def conversation_messages(self) -> bool:
        return self.reference is not None and self.reference.conversation_messages

    @property
    def goals_allowed(self) -> bool:
        return self.goals is None or self.goals.enabled

    @field_validator("version", mode="before")
    @classmethod
    def _require_exact_integer_version(cls, value: JsonValue) -> int:
        if type(value) is not int or value != 1:
            raise ValueError("version must be the integer 1")
        return value


@dataclass(frozen=True, slots=True)
class ResolvedRuntimePolicy:
    """Trusted effective policy plus immutable provenance and digest."""

    effective: RuntimePolicyV1
    source: RuntimePolicySnapshotSource
    canonical_json: str
    policy_hash: str


def runtime_policy_to_json(policy: RuntimePolicyV1) -> JsonObject:
    """Return the exact JSON-compatible persistence shape for a trusted policy."""
    match policy.summarization:
        case SummarizationAutoPolicyV1():
            summarization: JsonObject = {"mode": "auto"}
        case SummarizationPresetPolicyV1(preset=preset):
            summarization = {"mode": "preset", "preset": preset}
    result: JsonObject = {
        "version": policy.version,
        "filesystem": {"mode": policy.filesystem.mode},
        "todo": {"enabled": policy.todo.enabled},
        "summarization": summarization,
    }
    if policy.tool_approval is not None and not policy.tool_approval.is_default:
        result["tool_approval"] = policy.tool_approval.model_dump(mode="json", exclude_none=True)
    reference: JsonObject = {}
    if not policy.past_conversations:
        reference["past_conversations"] = False
    if policy.conversation_messages:
        reference["conversation_messages"] = True
    if reference:
        result["reference"] = reference
    if policy.async_subagents is not None and not policy.async_subagents.is_default:
        result["async_subagents"] = policy.async_subagents.model_dump(mode="json")
    return result


def canonical_runtime_policy_json(policy: RuntimePolicyV1) -> str:
    """Serialize a policy as compact, sorted, Unicode-preserving JSON."""
    return json.dumps(
        runtime_policy_to_json(policy),
        ensure_ascii=False,
        separators=(",", ":"),
        sort_keys=True,
    )


def resolve_runtime_policy(stored: Mapping[str, JsonValue] | None) -> ResolvedRuntimePolicy:
    """Strictly parse stored JSON or resolve NULL to the legacy-compatible defaults."""
    source: RuntimePolicySource = "legacy_compat" if stored is None else "stored"
    effective = (
        RuntimePolicyV1(version=1) if stored is None else RuntimePolicyV1.model_validate(stored)
    )
    canonical_json = canonical_runtime_policy_json(effective)
    return ResolvedRuntimePolicy(
        effective=effective,
        source=source,
        canonical_json=canonical_json,
        policy_hash=hashlib.sha256(canonical_json.encode("utf-8")).hexdigest(),
    )


def _fixed_server_policy() -> ResolvedRuntimePolicy:
    effective = RuntimePolicyV1(version=1)
    canonical_json = canonical_runtime_policy_json(effective)
    return ResolvedRuntimePolicy(
        effective=effective,
        source="server_owned",
        canonical_json=canonical_json,
        policy_hash=hashlib.sha256(canonical_json.encode("utf-8")).hexdigest(),
    )


ASSISTANT_RUNTIME_POLICY: Final = _fixed_server_policy()
SKILL_BUILDER_RUNTIME_POLICY: Final = _fixed_server_policy()
LEGACY_RUNTIME_POLICY: Final = resolve_runtime_policy(None)


def validate_runtime_policy_snapshot(
    policy_json: Mapping[str, JsonValue] | None,
    version: int | None,
    policy_hash: str | None,
    source: str | None,
) -> ResolvedRuntimePolicy | None:
    """Parse a persisted conversation policy tuple or reject it without reflecting data."""
    if policy_json is None and version is None and policy_hash is None and source is None:
        return None
    if policy_json is None or version is None or policy_hash is None or source is None:
        raise RuntimePolicySnapshotError
    if type(version) is not int or version != 1:
        raise RuntimePolicySnapshotError
    match source:
        case "legacy_compat":
            snapshot_source: RuntimePolicySnapshotSource = "legacy_compat"
        case "stored":
            snapshot_source = "stored"
        case "server_owned":
            snapshot_source = "server_owned"
        case _:
            raise RuntimePolicySnapshotError
    try:
        effective = RuntimePolicyV1.model_validate(policy_json)
    except (TypeError, ValueError):
        raise RuntimePolicySnapshotError from None
    if dict(policy_json) != runtime_policy_to_json(effective):
        raise RuntimePolicySnapshotError
    canonical_json = canonical_runtime_policy_json(effective)
    computed_hash = hashlib.sha256(canonical_json.encode("utf-8")).hexdigest()
    if policy_hash != computed_hash:
        raise RuntimePolicySnapshotError
    if (
        snapshot_source in {"legacy_compat", "server_owned"}
        and computed_hash != LEGACY_RUNTIME_POLICY.policy_hash
    ):
        raise RuntimePolicySnapshotError
    return ResolvedRuntimePolicy(
        effective=effective,
        source=snapshot_source,
        canonical_json=canonical_json,
        policy_hash=computed_hash,
    )


class RuntimePolicySnapshotError(Exception):
    """A stored runtime-policy tuple is incomplete, malformed, or internally inconsistent."""

    code = "RUNTIME_POLICY_SNAPSHOT_INVALID"

    def __str__(self) -> str:
        return self.code
