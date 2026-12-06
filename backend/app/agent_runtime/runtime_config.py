from __future__ import annotations

import uuid
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass, field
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
    from app.authz.runtime_access_planner import RuntimeAccessPlan
    from app.conversation_gate.policy import GatePolicy
    from app.guardrails.rules import RuleSet
    from app.guardrails.tool_risk import ToolRiskPolicy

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
class AsyncSubagentTarget:
    """A connected subagent the root agent may start in the background."""

    agent_id: str
    name: str  # the ``subagent_type`` the model names
    description: str
    notify_parent: bool = True
    update_strategy: str = "enqueue"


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
    # Additive public-facade field. Keep it keyword-only so legacy callers that
    # pass ``model_params`` (and later fields) positionally retain their exact
    # argument mapping.
    runtime_policy: ResolvedRuntimePolicy = field(
        default=LEGACY_RUNTIME_POLICY,
        kw_only=True,
    )
    steer_store: ChatSteerStore | None = field(
        default=None, kw_only=True, repr=False, compare=False
    )
    goal_context: str | None = field(default=None, kw_only=True)
    goal_followup: bool = field(default=False, kw_only=True)
    model_params: dict[str, Any] | None = None
    middleware_configs: list[dict[str, Any]] | None = None
    agent_skills: list[dict[str, Any]] | None = None
    agent_id: str | None = None
    agent_name: str | None = None
    provider_api_keys: dict[str, str | None] | None = None
    cost_per_input_token: float | None = None
    cost_per_output_token: float | None = None
    # Single source of truth for the model context limit (``models.context_window``).
    # Forwarded into the LangChain ``model.profile`` so deepagents' auto
    # SummarizationMiddleware triggers at ``0.85 × context_window`` — the same
    # number the chat context gauge reads. ``None`` keeps deepagents' own
    # profile/170k fallback (backward compatible for internal sub-agents).
    context_window: int | None = None
    # Hook framework correlation — populated by router/trigger executor.
    # NOTE: ``agent_id`` 가 설정되면 반드시 ``user_id`` 도 설정되어야 한다
    # (``__post_init__`` 가드). 일치하지 않으면 ValueError.
    user_id: str | None = None
    model_id: str | None = None
    llm_credential_id: str | None = None
    agent_owner_user_id: str | None = None
    caller_user_id: str | None = None
    # Private conversation row owner verified during interactive chat hydration.
    archive_owner_user_id: str | None = field(default=None, kw_only=True)
    credential_subject_user_id: str | None = None
    room_skill_connections: tuple[RoomSkillConnection, ...] = field(default=(), kw_only=True)
    identity_mode: str | None = None
    agent_runtime_name: str | None = None
    subagents_config: list[dict[str, Any]] | None = None
    subagent_display_names: dict[str, str] | None = None
    # W2-3 memory recall visibility — briefs of the long-term memory records
    # injected into this run's system prompt. Populated by the component
    # builder (``_load_memory_context``) during prepare, then shipped once per
    # run as the ``moldy.memory_recalled`` stream-head event (same contract as
    # ``subagent_display_names``). ``None``/empty → no event.
    recalled_memories: list[dict[str, Any]] | None = None
    # 스킬 스튜디오 phase 1 (AD-1/AD-2/AD-5) — ``standard`` 이외 값이면
    # ``_prepare_runtime_components`` 가 전용 분기(빌더 프롬프트/도구/드래프트
    # 마운트)를 탄다. ``resolve_agent_context`` 가 Agent.runtime_profile 에서
    # 판독해 채운다.
    runtime_profile: str = "standard"
    # 빌더 세션 컨텍스트 — conversation_id 역참조로 해석된 세션 식별자와
    # ADR-018 상대 워크스페이스 경로. 도구 클로저/권한 마운트가 사용한다.
    skill_builder_session_id: str | None = None
    draft_workspace_path: str | None = None
    # AD-5 ``moldy.skill_draft`` stream-head 페이로드 (recalled_memories 계약).
    # 파일 내용은 싣지 않는다 — 요약(경로/크기/변경 수)만 (§6-7).
    skill_draft_brief: dict[str, Any] | None = None
    # AD-4 스코프드 동의 — 이 세션에서 승인 카드 없이 실행이 허용된 도구명.
    # ``resolve_agent_context`` 가 session.tool_consents 를 읽어 **현재 드래프트의
    # requires_network 상태로 재검증한 뒤** 채운다. prepare 분기가 interrupt
    # 정책에서 제외한다. finalize_skill 은 절대 포함되지 않는다.
    skill_builder_consented_tools: list[str] | None = None
    # AD-4 — 승인 카드에 "이 세션에서 계속 허용" 옵션을 노출할 도구명.
    # eligible − consented − (requires_network 드래프트면 전부 제외).
    # 러너가 인터럽트 wire의 review_configs에 ``session_consent_eligible``
    # 플래그로 주석한다 (langchain ReviewConfig는 여분 키를 보존하지 않으므로
    # 우리 wire 계층에서 주입).
    skill_builder_consent_offer_tools: list[str] | None = None
    # Optional ordered fallback chain. Each entry is
    # ``{"provider": str, "model_name": str, "base_url": str | None,
    #   "model_id": str | None}`` and is tried in order when the primary
    # ``create_chat_model`` raises a recoverable error. Resolved by the
    # caller (chat_service / trigger_executor) so the executor stays free of
    # DB dependencies.
    model_fallback_chain: list[dict[str, Any]] | None = None
    # M-CHAT1b — when set, agent runs are forked off this LangGraph checkpoint
    # (used by edit / regenerate to branch off an earlier message instead of
    # appending to the thread tip).
    checkpoint_id: str | None = None
    # ADR-021 — plaintext secret values injected into this run (LLM api_key,
    # tool/MCP credentials, transport headers). Gathered eagerly by
    # ``conversation_stream_service`` and seeded into the run-scoped redaction
    # ContextVar by ``_run_agent_stream``; skill credentials union in lazily.
    # ``default_factory=set`` keeps it per-instance mutable (never shared) and
    # DB-free unit tests get an empty set with unchanged behaviour.
    secret_values: set[str] = field(default_factory=set)
    # F-06 — the run's ``RuntimeAccessPlan`` (allowed links, ``excluded_capabilities``;
    # no secret values). Children prepare from ``access_plan.sub_agent_links``.
    access_plan: RuntimeAccessPlan | None = None
    # H-06 (8.7): the root run's agent, whose spend tier a subagent's model calls use.
    usage_root_agent_id: str | None = None
    # "personal" / "tenant": whose key the LLM runs on (copied to token usage; plan P2 Q2).
    llm_credential_scope: str | None = None
    # Includes automatic matches and model defaults; llm_credential_id is the agent binding.
    resolved_model_credential_id: str | None = field(default=None, kw_only=True)
    resolved_model_credential_version: str | None = field(default=None, kw_only=True)
    model_default_credential_id: str | None = field(default=None, kw_only=True)
    # 1A: this conversation's attachment files and the model's vision support, loaded
    # by the run worker so preparation stays DB-free. ``None``: no attachments.
    attachment_inputs: AttachmentInputs | None = None
    # Guardrail rule set resolved from the company policy at the run's entry and pinned on
    # the run (guardrails/policy.py). ``guardrail_resolved=False``: the installation default.
    guardrail_rules: RuleSet | None = None
    guardrail_resolved: bool = False
    # Company actions per tool risk level (guardrails/tool_risk.py), resolved and pinned
    # with the rules. ``None``: every level keeps its default.
    tool_risk: ToolRiskPolicy | None = None
    # A tool call that needs approval in a run nobody watches (순번 13, 17.3): "wait" pauses
    # for the approval inbox, "block" answers a BLOCKED result. ``None``: a chat asks in
    # the conversation and an invoke (schedule, Agent API wait) blocks.
    unattended_approval: Literal["wait", "block"] | None = None
    # Memory policy plan 15 (5.2): the execution path that decides which memory the run may
    # read and write (``memory_paths``). Set by each entry; a resume takes its chain's origin.
    run_path: str = field(default="chat", kw_only=True)
    # Set only by the server after it resolves the child conversation and its delegation.
    independent_job: bool = field(default=False, kw_only=True)
    # Plan 15 (PR-B2, 5.4): the run whose chain keys automatic recall, the one-off recall
    # block the root agent's model calls carry (never the system prompt, the checkpoint or
    # a child agent), and the scopes ``search_memory`` may read (``None``: no tool).
    memory_run_id: str | None = field(default=None, kw_only=True)
    # Workflow tools (workflow-tool-plan 3.1): the person's published workflows this agent
    # links, read when the chat config is built; preparation turns them into tools for the
    # root chat run only (``WorkflowToolSpec``, no database access during preparation).
    workflow_tools: list[Any] = field(default_factory=list, kw_only=True)
    # Tools the conversation's owner allowed for this conversation (approval-modes-plan Q5).
    tool_grants: frozenset[str] = field(default_factory=frozenset, kw_only=True)
    memory_recall_block: str | None = field(default=None, kw_only=True)
    memory_search_scopes: str | None = field(default=None, kw_only=True)
    # Workflow W0 (plan 3.2): the JSON the root agent must answer with, inside the subset
    # ``structured_output.check_output_schema`` accepts. ``None``: a plain text answer.
    output_schema: dict[str, Any] | None = field(default=None, kw_only=True)
    # The root chat run may look up the runner's earlier conversations with this agent
    # (``app.conversation_reference``); decided when the chat config is built.
    past_conversations: bool = field(default=False, kw_only=True)
    # Connected subagents the root chat run may start in the background
    # (``app.async_tasks``); decided when the chat config is built.
    async_subagents: tuple[AsyncSubagentTarget, ...] = field(default=(), kw_only=True)
    # The run may send a request to another conversation of its user
    # (``app.conversation_messages``); decided when the chat config is built.
    conversation_messages: bool = field(default=False, kw_only=True)
    conversation_gate: GatePolicy | None = field(default=None, kw_only=True)
    room_peer_targets: tuple[tuple[str, str], ...] = field(default=(), kw_only=True, repr=False)
    room_instructions: str | None = field(default=None, kw_only=True, repr=False)
    room_resume_signature: bytes | None = field(default=None, kw_only=True, repr=False)

    @property
    def room_execution(self) -> RoomExecutionContext | None:
        """The server-verified assignment carried through root and delegated configs."""
        return self.org_context if isinstance(self.org_context, RoomExecutionContext) else None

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
        return self.cost_per_input_token, self.cost_per_output_token

    def __post_init__(self) -> None:
        # ADR-016 §6 — 프로덕션 callsite(``conversations`` 라우터,
        # ``trigger_executor``)는 ``agent_id`` + ``user_id`` 둘 다 채운다.
        # 한쪽만 채워진 상태로 hook framework 가 호출되면 권한 트레이싱이
        # silently None 으로 떨어져 "누구의 호출인가" 추적이 불가능해진다.
        # 즉시 fail-fast.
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
    memory_writes_allowed: bool = field(default=True, kw_only=True)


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
    # 17.3: a run nobody watches applies ``interrupt_on`` as inbox waits or BLOCKED results.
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
    # Frozen union of every participant's effective capability descriptor IDs
    # (``lease_descriptor_ids``); leaf guards dispatch only IDs in this set.
    descriptor_ids: frozenset[str] = frozenset()

    room_actor_policies: Mapping[str, RoomActorPolicy] = field(default_factory=dict, kw_only=True)

    def __reduce_ex__(self, protocol: object) -> NoReturn:
        raise TypeError("PreparedRunLease is process-local and cannot be serialized or copied")
