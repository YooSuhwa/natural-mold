from __future__ import annotations

import uuid
from collections.abc import Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import TYPE_CHECKING, Any, Literal, NoReturn

from deepagents.middleware.filesystem import FilesystemPermission
from langchain_core.language_models import BaseChatModel
from langchain_core.tools import BaseTool

from app.agent_runtime.runtime_policy import LEGACY_RUNTIME_POLICY, ResolvedRuntimePolicy
from app.authz.org_context import OrgContext
from app.authz.room_execution_context import RoomExecutionContext
from app.config import settings
from app.conversation_runs.room_controls import ROOM_CONTROL_VERSION, supports_room_controls

if TYPE_CHECKING:
    from app.agent_runtime.attachment_inputs import AttachmentInputs
    from app.agent_runtime.builder_v3.state import BuilderState
    from app.agent_runtime.chat_steer_protocol import ChatSteerStore
    from app.agent_runtime.room_actor_policy import RoomActorPolicy
    from app.agent_runtime.room_skill_connections import RoomSkillConnection
    from app.agent_runtime.runtime.placed_context import PlacedRecall
    from app.authz.execution_pins import CredentialPin
    from app.authz.runtime_access_planner import RuntimeAccessPlan
    from app.conversation_gate.policy import GatePolicy
    from app.guardrails.rules import RuleSet
    from app.guardrails.tool_risk import ToolRiskPolicy
    from app.llm_gateway.contracts import Route
    from app.llm_gateway.lifetime import StagedModels

_configured_data_root = Path(settings.data_root)
_DATA_DIR = (
    _configured_data_root
    if _configured_data_root.is_absolute()
    else Path(__file__).resolve().parents[2] / _configured_data_root
)


def runtime_data_dir() -> Path:
    """Return the current agent-runtime data root.

    Tests patch ``_DATA_DIR`` per isolated lane, so callers intentionally read
    it through this function at operation time rather than import time.
    """

    return _DATA_DIR


@dataclass(frozen=True, slots=True)
class ScheduleStop:
    """The stop condition of the schedule run this agent runs for (``schedule_stop``)."""

    trigger_run_id: uuid.UUID
    condition: str


@dataclass(frozen=True, slots=True)
class AsyncSubagentTarget:
    """A connected subagent the root agent may start in the background."""

    agent_id: str
    name: str
    description: str
    notify_parent: bool = True
    update_strategy: str = "enqueue"


@dataclass(frozen=True, slots=True)
class SpendModel:
    model_id: uuid.UUID
    input_rate: float | None
    output_rate: float | None
    agent_id: uuid.UUID | None = None
    credentials: tuple[CredentialPin, ...] = field(default=(), repr=False)


@dataclass
class AgentConfig:
    """에이전트 실행에 필요한 설정 묶음. executor 공용 함수들의 시그니처를 단순화.

    Multi-user (ADR-016 §6) — 프로덕션 진입점(``routers/conversations.py``,
    ``trigger_executor``)은 ``agent_id`` 와 ``user_id`` 를 항상 함께 채워야
    한다. ``__post_init__`` 가 둘 중 하나만 설정된 경우(특히 ``agent_id`` 는
    있는데 ``user_id`` 가 비어 있는 케이스)를 즉시 ``ValueError`` 로 차단해
    hook framework / 권한 트레이싱이 silently None 으로 떨어지지 않도록 한다.
    DB-free 단위 테스트는 두 필드 모두 비워두면 종전처럼 통과한다.
    """

    provider: str
    model_name: str
    api_key: str | None
    base_url: str | None
    system_prompt: str
    tools_config: list[dict[str, Any]]
    thread_id: str
    org_context: OrgContext = field(kw_only=True)
    runtime_policy: ResolvedRuntimePolicy = field(
        default=LEGACY_RUNTIME_POLICY,
        kw_only=True,
    )
    steer_store: ChatSteerStore | None = field(
        default=None, kw_only=True, repr=False, compare=False
    )
    goal_context: str | None = field(default=None, kw_only=True)
    goal_followup: bool = field(default=False, kw_only=True)
    goal_placed: tuple[tuple[str, str], ...] = field(default=(), kw_only=True, repr=False)
    goal_keep_question: Callable[[str], Awaitable[None]] | None = field(
        default=None, kw_only=True, repr=False, compare=False
    )
    model_params: dict[str, Any] | None = None
    model_catalog: dict[str, Any] = field(default_factory=dict, kw_only=True, repr=False)
    staged_models: StagedModels | None = field(
        default=None, kw_only=True, repr=False, compare=False
    )
    middleware_configs: list[dict[str, Any]] | None = None
    agent_skills: list[dict[str, Any]] | None = None
    unplanned_skills: bool = field(default=False, kw_only=True)
    agent_id: str | None = None
    agent_name: str | None = None
    provider_api_keys: dict[str, str | None] | None = None
    cost_per_input_token: float | None = None
    cost_per_output_token: float | None = None
    context_window: int | None = None
    user_id: str | None = None
    model_id: str | None = None
    llm_credential_id: str | None = None
    agent_owner_user_id: str | None = None
    caller_user_id: str | None = None
    archive_owner_user_id: str | None = field(default=None, kw_only=True)
    credential_subject_user_id: str | None = None
    room_skill_connections: tuple[RoomSkillConnection, ...] = field(default=(), kw_only=True)
    identity_mode: str | None = None
    agent_runtime_name: str | None = None
    subagents_config: list[dict[str, Any]] | None = None
    subagent_display_names: dict[str, str] | None = None
    recalled_memories: list[dict[str, Any]] | None = None
    runtime_profile: str = "standard"
    skill_builder_session_id: str | None = None
    draft_workspace_path: str | None = None
    skill_draft_brief: dict[str, Any] | None = None
    skill_builder_consented_tools: list[str] | None = None
    skill_builder_consent_offer_tools: list[str] | None = None
    model_fallback_chain: list[dict[str, Any]] | None = None
    checkpoint_id: str | None = None
    secret_values: set[str] = field(default_factory=set)
    access_plan: RuntimeAccessPlan | None = None
    usage_root_agent_id: str | None = None
    execution_credentials: tuple[CredentialPin, ...] = field(default=(), init=False, repr=False)
    child_spend_models: dict[str, SpendModel] = field(default_factory=dict, kw_only=True)
    system_model_route: Route | None = field(default=None, kw_only=True, repr=False)
    llm_credential_scope: str | None = None
    resolved_model_credential_id: str | None = field(default=None, kw_only=True)
    resolved_model_credential_version: str | None = field(default=None, kw_only=True)
    model_default_credential_id: str | None = field(default=None, kw_only=True)
    attachment_inputs: AttachmentInputs | None = None
    guardrail_rules: RuleSet | None = None
    guardrail_resolved: bool = False
    tool_risk: ToolRiskPolicy | None = None
    legacy_document_approval: bool = field(default=False, kw_only=True)
    unattended_approval: Literal["wait", "block"] | None = None
    run_path: str = field(default="chat", kw_only=True)
    schedule_stop: ScheduleStop | None = field(default=None, kw_only=True)
    independent_job: bool = field(default=False, kw_only=True)
    memory_run_id: str | None = field(default=None, kw_only=True)
    workflow_tools: list[Any] = field(default_factory=list, kw_only=True)
    tool_grants: frozenset[str] = field(default_factory=frozenset, kw_only=True)
    memory_recall_block: str | None = field(default=None, kw_only=True)
    shared_memo: str = field(default="", kw_only=True, repr=False)
    memory_recalls_placed: tuple[PlacedRecall, ...] = field(default=(), kw_only=True, repr=False)
    regeneration_note: str | None = field(default=None, kw_only=True, repr=False)
    regenerated_question: str | None = field(default=None, kw_only=True)
    memory_search_scopes: str | None = field(default=None, kw_only=True)
    output_schema: dict[str, Any] | None = field(default=None, kw_only=True)
    past_conversations: bool = field(default=False, kw_only=True)
    async_subagents: tuple[AsyncSubagentTarget, ...] = field(default=(), kw_only=True)
    conversation_messages: bool = field(default=False, kw_only=True)
    conversation_gate: GatePolicy | None = field(default=None, kw_only=True)
    room_peer_targets: tuple[tuple[str, str], ...] = field(default=(), kw_only=True, repr=False)
    room_instructions: str | None = field(default=None, kw_only=True, repr=False)
    room_dates: tuple[tuple[str, str], ...] = field(default=(), kw_only=True, repr=False)
    room_instructions_placed: tuple[tuple[str, str], ...] = field(
        default=(), kw_only=True, repr=False
    )
    room_resume_signature: bytes | None = field(default=None, kw_only=True, repr=False)
    connection_requirements: list[dict[str, Any]] = field(
        default_factory=list, kw_only=True, repr=False
    )
    """Collect mode (2-2): the required connections a start waits for (internal form)."""
    conversation_run_id: str | None = field(default=None, kw_only=True, repr=False)
    """The ``ConversationRun`` of a run prepared under another id (an Agent API run's public
    id). The graph, the model ledger and the tool information block find the run by it."""

    @property
    def room_execution(self) -> RoomExecutionContext | None:
        """The server-verified assignment carried through root and delegated configs."""
        return self.org_context if isinstance(self.org_context, RoomExecutionContext) else None

    @property
    def connection_skipped(self) -> list[dict[str, Any]]:
        """Optional tools this run starts without (internal requirement format)."""
        return list(self.access_plan.connection_skipped) if self.access_plan else []

    def add_connection_skipped(self, items: Sequence[Mapping[str, Any]]) -> None:
        """Count a subagent's left-out links as this run's too (one entry per resource),
        so the answer's notice lists them. They offer no substitute here: the subagent's
        own graph refuses, and this run does not have their tools. A link this run left
        out too keeps this run's own offer."""
        if not items or self.access_plan is None:
            return
        from app.credentials.connection_requirements import merged_children

        combined = merged_children(self.access_plan.connection_skipped, items)
        self.access_plan = replace(self.access_plan, connection_skipped=tuple(combined))

    @property
    def model_system_prompt(self) -> str:
        return self.system_prompt

    @property
    def room_text_only(self) -> bool:
        return self.conversation_gate is not None and self.conversation_gate.surface == "room_text"

    @property
    def room_controls_enabled(self) -> bool:
        room = self.room_execution
        return (
            self.room_text_only
            and room is not None
            and supports_room_controls(room.control_version)
        )

    @property
    def extended_room_controls(self) -> bool:
        room = self.room_execution
        return (
            self.room_text_only
            and room is not None
            and room.control_version == ROOM_CONTROL_VERSION
        )

    @property
    def stream_token_rates(self) -> tuple[float | None, float | None]:
        """One tariff can price an entire room stream only when its model route is unambiguous."""
        if self.room_execution is not None:
            from app.agent_runtime.middleware_registry import middleware_model_providers, never_runs

            if self.model_fallback_chain or self.subagents_config or self.subagent_display_names:
                return None, None
            for config in self.middleware_configs or ():
                kind = str(config.get("type"))
                if not never_runs(kind) and any(
                    middleware_model_providers(kind, config.get("params"))
                ):
                    return None, None
        from app.agent_runtime.protocol_usage_normalization import InputRate

        return (
            InputRate.of(
                self.cost_per_input_token,
                cache_read=self.model_catalog.get("cost_per_cache_read_token"),
                cache_write=self.model_catalog.get("cost_per_cache_write_token"),
            ),
            self.cost_per_output_token,
        )

    def __post_init__(self) -> None:
        if self.agent_id and not self.user_id:
            raise ValueError(
                "AgentConfig.user_id is required when agent_id is set "
                "(production callsite forgot to propagate authenticated user)."
            )
        room = self.room_execution
        if room is not None and self.thread_id != str(room.conversation_id):
            raise ValueError("Room thread must be the conversation named by its binding")


@dataclass
class OrganizationChatConfig(AgentConfig):
    """Org policy for an ordinary conversation, retained when its run config is cloned."""

    archive_days: int = field(kw_only=True)
    main_output_limit: int | None = field(default=None, kw_only=True)
    memory_writes_allowed: bool = field(default=True, kw_only=True)
    user_profile_context: str = field(default="", repr=False, kw_only=True)

    @property
    def model_system_prompt(self) -> str:
        """The worker attaches the pinned policy after resolving the chat configuration."""
        policy = self.conversation_gate
        if not self.user_profile_context or (policy is not None and policy.text_only_model):
            return self.system_prompt
        base = self.system_prompt.rstrip()
        return f"{base}\n\n{self.user_profile_context}" if base else self.user_profile_context


@dataclass
class BuilderGraphConfig(AgentConfig):
    initial_state: BuilderState = field(kw_only=True)


@dataclass
class AssistantGraphConfig(AgentConfig):
    target_agent_id: uuid.UUID = field(kw_only=True)
    compile_graph: Callable[..., Any] = field(kw_only=True)


@dataclass
class WorkflowEditGraphConfig(AgentConfig):
    workflow_id: uuid.UUID = field(kw_only=True)


@dataclass
class RuntimeComponents:
    model_candidates: list[BaseChatModel]
    model: BaseChatModel
    tools: list[BaseTool]
    middleware: list[Any]
    system_prompt: str
    skills_sources: list[str] | None
    backend: Any | None
    memory_sources: list[str] | None
    permissions: list[FilesystemPermission]
    interrupt_on: dict[str, Any] | None
    unattended: Literal["wait", "block"] | None = None


ToolAccessClass = Literal[
    "snapshot_safe",
    "resolved_external",
    "run_output",
    "live_application_resource",
]
TOOL_ACCESS_CLASSES: frozenset[str] = frozenset(
    ("snapshot_safe", "resolved_external", "run_output", "live_application_resource")
)


@dataclass(frozen=True, slots=True)
class PreparedRunBinding:
    """Exact run/conversation/user/org/tenant identity a prepared lease is bound to."""

    tenant_id: uuid.UUID
    org_id: uuid.UUID
    user_id: uuid.UUID
    agent_id: uuid.UUID
    conversation_id: uuid.UUID
    run_id: uuid.UUID
    thread_id: str
    participant_paths: tuple[str, ...] = ()
    independent_job: bool = field(default=False, kw_only=True)
    room_context: RoomExecutionContext | None = field(default=None, kw_only=True)


@dataclass(frozen=True, eq=False, slots=True)
class PreparedRunLease:
    """Process-local, fully prepared run (parent Task 10).

    Holds the compiled root/child runtimes, converted messages, LangGraph
    config, lease-bound checkpointer and seed, immutable snapshots, tool access
    classes and resolved secret values. Only ``digest`` (non-secret) is ever
    persisted; the lease itself refuses pickling/copying so it cannot be
    reconstructed from durable rows.
    """

    binding: PreparedRunBinding
    token: str = field(repr=False)
    digest: str
    runnable: Any = field(repr=False)
    child_runnables: Mapping[str, Any] = field(repr=False)
    messages: tuple[Any, ...] = field(repr=False)
    config: Mapping[str, Any] = field(repr=False)
    checkpointer: Any = field(repr=False)
    checkpoint_seed: Any = field(repr=False)
    snapshots: Mapping[str, Any] = field(repr=False)
    tool_access: Mapping[str, ToolAccessClass]
    secret_values: frozenset[str] = field(repr=False)
    close: Callable[[], Awaitable[None]] | None = field(default=None, repr=False)
    descriptor_ids: frozenset[str] = frozenset()

    room_actor_policies: Mapping[str, RoomActorPolicy] = field(default_factory=dict, kw_only=True)

    def __reduce_ex__(self, protocol: object) -> NoReturn:
        raise TypeError("PreparedRunLease is process-local and cannot be serialized or copied")
