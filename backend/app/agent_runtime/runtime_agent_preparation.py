"""Runtime component and agent preparation behind the legacy facade.

Collaborators that tests patch on ``runtime_component_builder`` are resolved
through the live facade at call time.
"""

from __future__ import annotations

import logging
import time
import uuid
from collections.abc import Sequence
from contextlib import nullcontext
from dataclasses import replace
from typing import Any

from langchain_core.tools import BaseTool

from app.agent_runtime.archive_summarization import chat_archive_build
from app.agent_runtime.chat_steer_middleware import root_steer_middleware
from app.agent_runtime.message_utils import RuntimeMessage
from app.agent_runtime.moldy_budget import is_main
from app.agent_runtime.offload_storage import ScopedOffloadBackend
from app.agent_runtime.omitted_media import OmittedMediaMiddleware
from app.agent_runtime.run_secrets import add_run_secrets, collect_secret_values
from app.agent_runtime.runtime.goal_run import goal_setup_allowed
from app.agent_runtime.runtime.middleware_slots import root_input_stack
from app.agent_runtime.runtime.root_context import RoomInstructionMiddleware
from app.agent_runtime.runtime_config import (
    AgentConfig,
    AssistantGraphConfig,
    BuilderGraphConfig,
    OrganizationChatConfig,
    RuntimeComponents,
    WorkflowEditGraphConfig,
)
from app.agent_runtime.runtime_facade_bindings import runtime_attr
from app.agent_runtime.runtime_hydration_guard import assert_pre_marker
from app.agent_runtime.runtime_preparation import (
    prepare_runtime_components_impl as _prepare_runtime_components_impl,
)
from app.agent_runtime.runtime_preparation_skill_builder import (
    prepare_skill_builder_components_impl as _prepare_skill_builder_components_impl,
)
from app.agent_runtime.runtime_preparation_support import (
    add_skill_secrets_to_run_impl as _add_skill_secrets_to_run_impl,
)
from app.agent_runtime.runtime_preparation_support import (
    append_builtin_tools_impl as _append_builtin_tools_impl,
)
from app.agent_runtime.runtime_preparation_support import (
    configured_recursion_limit_impl as _configured_recursion_limit_impl,
)
from app.agent_runtime.runtime_preparation_support import (
    scoped_runtime_backend_impl as _scoped_runtime_backend_impl,
)
from app.agent_runtime.runtime_preparation_support import (
    selected_skill_slugs_impl as _selected_skill_slugs_impl,
)
from app.agent_runtime.tool_factory import create_builtin_tool
from app.config import settings
from app.conversation_gate.checkpoint import ProtectedCheckpointSaver, protect_checkpointer
from app.conversation_gate.model_middleware import chat_model_build
from app.conversation_gate.observations import unattended_output
from app.database import tenant_session
from app.guardrails.events import RunScope, parse_uuid
from app.guardrails.run import effective_rules, guard_for
from app.llm_gateway.system_chat import graph_model
from app.tenancy.checkpoint_audit import checkpoint_tenant

logger = logging.getLogger("app.agent_runtime.runtime_component_builder")

_TEMPORAL_BUILTIN_TOOL_KEYS = (
    "builtin:current_datetime",
    "builtin:resolve_relative_date",
    "builtin:calculator",
)
_DB_FREE_ACTOR_ID = uuid.UUID("00000000-0000-4000-8000-000000000000")


def _scoped_runtime_backend(
    cfg: AgentConfig,
    *,
    run_id: str | None,
) -> ScopedOffloadBackend:
    """Build the trusted owner/conversation/run/actor storage boundary."""
    return _scoped_runtime_backend_impl(
        cfg,
        run_id=run_id,
        data_dir=runtime_attr("_DATA_DIR"),
        db_free_actor_id=_DB_FREE_ACTOR_ID,
    )


def _tool_approval_kwargs(cfg: Any) -> dict[str, Any]:
    """The run's tool approval plan, passed only when it changes anything (approval-modes-plan),
    so builders and test doubles that predate it keep their signature. An unattended run's file
    rule reads the tools saved to always ask from it as well."""
    from app.approvals.tool_modes import UNATTENDED_PATHS, plan_for

    plan = plan_for(cfg)
    if plan is None:
        return {}
    saved = plan.path in UNATTENDED_PATHS and bool(plan.legacy_always)
    return {"tool_approval": plan} if plan.acts or saved else {}


def _own_files_kwargs(cfg: Any) -> dict[str, bool]:
    """A run nobody watches keeps its file rule after an approval resumed it like a chat."""
    from app.approvals.tool_modes import UNATTENDED_PATHS

    return {"own_files": True} if cfg.run_path in UNATTENDED_PATHS else {}


def _unwatched(cfg: AgentConfig, *, is_trigger_mode: bool) -> bool:
    """Nobody can answer a question of this run or hand it another file, also after an approval
    resumed it like a chat. Whoever called an Agent API stream (``block``) reads along."""
    from app.approvals.tool_modes import UNWATCHED_PATHS

    return is_trigger_mode or (
        cfg.run_path in UNWATCHED_PATHS and cfg.unattended_approval != "block"
    )


def _structured_output_kwargs(cfg: AgentConfig) -> dict[str, Any]:
    """``response_format`` for a run that declares an output schema (workflow W0).

    Empty otherwise, so ``build_agent`` stand-ins without the parameter keep working.
    """
    if cfg.output_schema is None:
        return {}
    from app.agent_runtime.structured_output import response_format_for

    return {"response_format": response_format_for(cfg.output_schema)}


def _configured_recursion_limit(cfg: AgentConfig) -> int | None:
    return _configured_recursion_limit_impl(cfg)


def _append_temporal_tools(tools: list[BaseTool]) -> None:
    """Ensure date/time grounding tools are always available to agents."""

    _append_builtin_tools_impl(
        tools,
        keys=_TEMPORAL_BUILTIN_TOOL_KEYS,
        create_builtin_tool=create_builtin_tool,
    )


def _append_e2e_scripted_search_tool(tools: list[BaseTool]) -> None:
    """Attach the deterministic scripted ``tavily_search`` tool for E2E only.

    Gated by ``e2e_scripted_model_enabled`` (which already refuses to run in
    production), so real deployments never see this tool. Mirrors
    ``_append_temporal_tools`` so the E2E search-group fixture
    (``E2E_SEARCH_GROUP``) can emit consecutive search calls whose results the
    frontend aggregates into domain badges + a source count — without any
    network call or product behavior change.
    """

    if not settings.e2e_scripted_model_enabled:
        return
    _append_builtin_tools_impl(
        tools,
        keys=("builtin:e2e_scripted_search",),
        create_builtin_tool=create_builtin_tool,
    )


def _append_e2e_ui_data_demo_tool(tools: list[BaseTool]) -> None:
    """Attach the deterministic generative-UI demo tool for E2E only.

    Gated by ``e2e_scripted_model_enabled`` so real deployments never see it.
    Lets the ``E2E_UI_DATA_DEMO`` fixture drive one ``moldy.ui_data`` event
    (``demo_note``) end-to-end without any product behavior change.
    """

    if not settings.e2e_scripted_model_enabled:
        return
    _append_builtin_tools_impl(
        tools,
        keys=("builtin:e2e_ui_data_demo",),
        create_builtin_tool=create_builtin_tool,
    )


def _add_skill_secrets_to_run(skill_ctx: Any, cfg: AgentConfig) -> None:
    """ADR-021 — union resolved skill credential plaintext into the run set.

    After ``resolve_runtime_credentials`` populates
    ``descriptor.credential_bindings[*].decrypted`` (``dict[str, str]``), feed
    those plaintext values to the run-scoped redaction set. ``add_run_secrets``
    is a no-op when the run ContextVar is unset.

    Also union into ``cfg.secret_values`` — not just the ContextVar copy that
    ``set_run_secrets`` installs. The run worker masks error_message *after* the
    ContextVar is reset, reading ``cfg.secret_values`` (see
    ``conversation_run_worker._redact_run_error_message``), so lazy skill
    credentials must land there too or they'd escape error_message redaction.
    """

    _add_skill_secrets_to_run_impl(
        skill_ctx,
        cfg,
        add_run_secrets=add_run_secrets,
        collect_secret_values=collect_secret_values,
    )


def _selected_skill_slugs(agent_skills: list[dict[str, Any]] | None) -> list[str]:
    return _selected_skill_slugs_impl(agent_skills)


async def _prepare_skill_builder_components(
    cfg: AgentConfig,
    *,
    is_trigger_mode: bool,
    include_ask_user: bool,
    run_id: str | None = None,
    scope_offload_backend: bool = False,
) -> RuntimeComponents:
    """Build the isolated Skill Builder runtime through fresh facade bindings."""

    return await _prepare_skill_builder_components_impl(
        cfg,
        is_trigger_mode=is_trigger_mode,
        include_ask_user=include_ask_user,
        run_id=run_id,
        scope_offload_backend=scope_offload_backend,
        bindings=runtime_attr("_runtime_preparation_bindings")(),
    )


async def _prepare_runtime_components(
    cfg: AgentConfig,
    *,
    is_trigger_mode: bool,
    include_ask_user: bool,
    include_agent_memory_file: bool,
    timings: dict[str, int] | None = None,
    run_id: str | None = None,
    scope_offload_backend: bool = False,
) -> RuntimeComponents:
    """Build reusable Deep Agents runtime pieces for a parent or child agent."""
    assert_pre_marker("_prepare_runtime_components")
    if cfg.independent_job:
        raise PermissionError("independent_job_requires_lease")
    if cfg.goal_followup and not goal_setup_allowed(
        cfg.runtime_profile, cfg.middleware_configs or []
    ):
        raise ValueError("goal_followup_runtime_restricted")
    if cfg.runtime_profile == "skill_builder":
        return await runtime_attr("_prepare_skill_builder_components")(
            cfg,
            is_trigger_mode=is_trigger_mode,
            include_ask_user=include_ask_user,
            run_id=run_id,
            scope_offload_backend=scope_offload_backend,
        )
    return await _prepare_runtime_components_impl(
        cfg,
        is_trigger_mode=is_trigger_mode,
        include_ask_user=include_ask_user,
        include_agent_memory_file=include_agent_memory_file,
        timings=timings,
        run_id=run_id,
        scope_offload_backend=scope_offload_backend,
        bindings=runtime_attr("_runtime_preparation_bindings")(),
    )


async def _prepare_agent(
    cfg: AgentConfig,
    *,
    messages_history: Sequence[RuntimeMessage],
    is_trigger_mode: bool = False,
    run_id: str | None = None,
) -> tuple[Any, list, dict]:
    """에이전트 빌드 + 설정. stream/invoke 공용.

    ``is_trigger_mode=True`` 는 트리거(invoke) 모드 indicator — 사용자가 없으므로
    (a) ``ask_user`` 도구 미주입(호출 시 영원히 hang), (b) HiTL ``interrupt_on``
    을 None 으로 강제 override 하여 위험 도구 승인 게이트도 자동 통과.
    """
    assert_pre_marker("_prepare_agent")
    room = cfg.room_execution
    if room is not None and (
        is_trigger_mode
        or cfg.runtime_profile != "standard"
        or cfg.run_path != "chat"
        or cfg.agent_id != str(room.agent_id)
        or cfg.thread_id != str(room.conversation_id)
        or room.run_id is None
        or run_id != str(room.run_id)
    ):
        raise PermissionError("room_run_binding_mismatch")
    if isinstance(cfg, BuilderGraphConfig | AssistantGraphConfig | WorkflowEditGraphConfig):
        configurable = {"thread_id": cfg.thread_id, **checkpoint_tenant(cfg.org_context.tenant_id)}
        if run_id is not None:
            configurable["moldy_run_id"] = run_id
        if cfg.checkpoint_id is not None:
            configurable["checkpoint_id"] = cfg.checkpoint_id
        if isinstance(cfg, BuilderGraphConfig):
            from app.agent_runtime.builder_v3.graph import compile_graph

            configurable.update(
                moldy_org_id=str(cfg.org_context.org_id),
                moldy_user_id=str(cfg.org_context.user_id),
                moldy_agent_id=cfg.agent_id,
            )
            return compile_graph(_fenced_saver()), [], {"configurable": configurable}

        if isinstance(cfg, WorkflowEditGraphConfig):
            from app.workflows.editor_graph import compile_workflow_editor

            return compile_workflow_editor(cfg, _fenced_saver()), [], {"configurable": configurable}

        from app.agent_runtime.assistant.tools.helpers import get_agent_with_eager_load
        from app.authz.assistant_scope import WRITE
        from app.error_codes import conversation_not_found
        from app.llm_gateway.credentials import scripted_chat

        async with tenant_session(cfg.org_context) as db:
            if (
                await get_agent_with_eager_load(
                    db, cfg.target_agent_id, cfg.org_context, permission=WRITE
                )
                is None
            ):
                raise conversation_not_found()
            model = graph_model(cfg, "assistant", run_id)
            if model is None:
                model = scripted_chat(cfg.provider, cfg.model_name)
            assistant = cfg.compile_graph(
                db,
                cfg.target_agent_id,
                cfg.org_context,
                model,
                _fenced_saver(),
                conversation_id=uuid.UUID(cfg.thread_id),
            )
        return assistant, [], {"configurable": configurable}
    prepare_started = time.perf_counter()
    last_mark = prepare_started
    timings: dict[str, int] = {}

    def mark_timing(name: str) -> None:
        nonlocal last_mark
        now = time.perf_counter()
        timings[name] = int((now - last_mark) * 1000)
        last_mark = now

    unwatched = _unwatched(cfg, is_trigger_mode=is_trigger_mode)
    components = await runtime_attr("_prepare_runtime_components")(
        cfg,
        is_trigger_mode=is_trigger_mode,
        include_ask_user=not unwatched,
        include_agent_memory_file=True,
        timings=timings,
        run_id=run_id,
        scope_offload_backend=run_id is not None,
    )
    delegated = []
    if cfg.subagents_config and cfg.run_path == "chat" and not is_trigger_mode:
        from app.agent_runtime.delegated_child_control import DelegatedTaskDispatch, task_lifecycles

        if targets := task_lifecycles(cfg.subagents_config):
            delegated.append(DelegatedTaskDispatch(targets))
    model_gate = (
        cfg.conversation_gate
        if cfg.run_path in ("chat", "channel") and cfg.runtime_profile == "standard"
        else None
    )
    attachments = []
    inputs = cfg.attachment_inputs
    if inputs and (inputs.files or not unwatched) and cfg.runtime_profile == "standard":
        from app.agent_runtime.attachment_inputs import AttachmentInputMiddleware

        attachments.append(
            AttachmentInputMiddleware(
                replace(inputs, working_tools=frozenset()) if unwatched else inputs,
                context_window=128000 if cfg.provider == "e2e_scripted" else cfg.context_window,
                text_only_tools=model_gate is not None and model_gate.text_only_model,
            )
        )
    from app.agent_runtime.saved_documents import tools_for

    saved, interruption = tools_for(cfg, run_id, is_trigger_mode, components.interrupt_on)
    attachments.extend(saved)
    middleware = root_input_stack(
        answer_observation=unattended_output(cfg, run_id),
        room_instructions=RoomInstructionMiddleware.for_config(cfg),
        delegated_dispatch=delegated,
        configured=components.middleware or (),
        omitted_media=[OmittedMediaMiddleware()] if cfg.run_path == "chat" else (),
        steer=root_steer_middleware(cfg, run_id=run_id, is_trigger_mode=is_trigger_mode),
        attachments=attachments,
    )
    guard = guard_for(
        effective_rules(cfg),
        cfg.org_context.tenant_id,
        RunScope(
            cfg.org_context,
            conversation_id=parse_uuid(cfg.thread_id),
            agent_id=parse_uuid(cfg.agent_id),
            run_id=run_id,
        ),
        interactive=True,
    )
    last_mark = time.perf_counter()

    build_started = time.perf_counter()
    if cfg.room_execution is not None:
        if not isinstance(components.backend, ScopedOffloadBackend):
            raise ValueError("room_scoped_backend_required")
        archive_scope = chat_archive_build(
            components.backend, writes_enabled=False, retention_days=0
        )
    elif (
        isinstance(components.backend, ScopedOffloadBackend)
        and cfg.archive_owner_user_id is not None
        and cfg.run_path == "chat"
        and cfg.runtime_profile == "standard"
        and not is_trigger_mode
    ):
        archive_scope = chat_archive_build(
            components.backend,
            writes_enabled=settings.chat_archive_writes_enabled,
            retention_days=cfg.archive_days if isinstance(cfg, OrganizationChatConfig) else None,
        )
    else:
        archive_scope = nullcontext()
    saver = protect_checkpointer(
        _fenced_saver(),
        cfg.conversation_gate if cfg.run_path in ("chat", "channel") else None,
        thread_id=cfg.thread_id,
        run_id=run_id,
    )
    with archive_scope, chat_model_build(model_gate, room=cfg.room_execution):
        agent = runtime_attr("build_agent")(
            components.model,
            components.tools,
            components.system_prompt,
            middleware=middleware or None,
            interrupt_on=interruption,
            checkpointer=saver,
            backend=components.backend,
            skills=components.skills_sources,
            memory=components.memory_sources,
            permissions=components.permissions,
            name=cfg.agent_runtime_name or f"agent_{cfg.thread_id[:8]}",
            subagents=cfg.subagents_config,
            runtime_policy=cfg.runtime_policy,
            guard=guard,
            tool_risk=cfg.tool_risk,
            unattended=components.unattended,
            **_own_files_kwargs(cfg),
            **_structured_output_kwargs(cfg),
            **_tool_approval_kwargs(cfg),
        )
    if isinstance(saver, ProtectedCheckpointSaver):
        saver.bind_graph(agent, memory_sources=components.memory_sources)
    if isinstance(saver, ProtectedCheckpointSaver) or is_main(components.tools):
        agent = agent.bind(durability="sync")
    timings["build_agent_ms"] = int((time.perf_counter() - build_started) * 1000)
    last_mark = time.perf_counter()

    convert = runtime_attr("convert_to_langchain_messages")
    lc_messages = (
        convert(messages_history, schedule=True)
        if cfg.run_path == "trigger"
        else convert(messages_history)
    )
    mark_timing("messages_ms")
    configurable: dict[str, Any] = {
        "thread_id": cfg.thread_id,
        **checkpoint_tenant(cfg.org_context.tenant_id),
    }
    if graph_run_id := cfg.conversation_run_id or run_id:
        configurable["moldy_run_id"] = graph_run_id
    config: dict[str, Any] = {"configurable": configurable}
    recursion_limit = runtime_attr("_configured_recursion_limit")(cfg)
    if recursion_limit is not None:
        config["recursion_limit"] = recursion_limit
    if cfg.checkpoint_id:
        config["configurable"]["checkpoint_id"] = cfg.checkpoint_id

    timings["total_ms"] = int((time.perf_counter() - prepare_started) * 1000)
    timing_payload = " ".join(f"{key}={value}" for key, value in timings.items())
    log_message = (
        "agent_prepare_timing "
        f"agent_id={cfg.agent_id} thread_id={cfg.thread_id} "
        f"tools={len(components.tools)} skills={len(cfg.agent_skills or [])} "
        f"{timing_payload}"
    )
    logger.debug(log_message)
    if timings["total_ms"] >= 250:
        logger.info(log_message)

    return agent, lc_messages, config


def _fenced_saver() -> Any:
    from app.agent_runtime.checkpointer import get_checkpointer
    from app.agent_runtime.recovery_checkpoint_saver import fenced_chat_checkpointer

    return fenced_chat_checkpointer(get_checkpointer())
