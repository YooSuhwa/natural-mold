"""Pre-graph runtime component preparation.

The compatibility facade passes a fresh immutable binding snapshot on every
call.  This keeps its established monkeypatch surface effective without a
reverse import from the implementation boundary.
"""

from __future__ import annotations

import asyncio
import logging
from functools import partial
from typing import Any
from uuid import UUID

from langchain_core.tools import BaseTool
from sqlalchemy import select

from app.agent_runtime.mcp_tool_loader import (
    built_substitutes,
    builtin_substitute_configs,
    connection_requirement,
    free_substitutes,
    substitute_configs,
)
from app.agent_runtime.memory_paths import memory_access
from app.agent_runtime.moldy_refused_calls import NO_SCRIPT, shown_only
from app.agent_runtime.room_call_guard import RoomCallGuard, room_candidate
from app.agent_runtime.runtime import memory_context
from app.agent_runtime.runtime.connection_guard import (
    pinned_guard,
    place_subagent_guards,
    with_connection_guard,
)
from app.agent_runtime.runtime.gateway_chat import limits_for
from app.agent_runtime.runtime.goal_run import (
    GOAL_READ_BUILTINS,
    GoalRunMiddleware,
    readable_goal_tool_configs,
)
from app.agent_runtime.runtime.memory_recall_middleware import MemoryRecallMiddleware
from app.agent_runtime.runtime.middleware_catalog import middleware_catalog
from app.agent_runtime.runtime.model_refusal import (
    RefusalNoticeMiddleware,
    RefusalRetry,
    retry_from_settings,
)
from app.agent_runtime.runtime.repeated_steps import RepeatedStepsGuard
from app.agent_runtime.runtime.root_context import RegenerationNoteMiddleware
from app.agent_runtime.runtime.shared_memo import memo_governed, memo_proposals_enabled
from app.agent_runtime.runtime.stream_guard import PartialStreamMiddleware
from app.agent_runtime.runtime.usage_guard import with_usage_guard
from app.agent_runtime.runtime_config import AgentConfig, RuntimeComponents
from app.agent_runtime.runtime_hydration_guard import assert_pre_marker
from app.agent_runtime.runtime_policy_capabilities import STORED_RESERVED_TOOL_NAMES
from app.agent_runtime.runtime_preparation_support import RuntimePreparationBindings
from app.agent_runtime.tool_manifest import build_tool_manifest_prompt, pinned_tool_manifest
from app.agent_runtime.tools.memory import build_memory_search_tool
from app.cancel_deferred import finish_then_cancel
from app.config import settings
from app.guardrails.events import parse_uuid
from app.guardrails.legacy import covered_by_guardrails
from app.guardrails.refusal_audit import record_refusal_resend
from app.guardrails.run import effective_rules
from app.guardrails.tool_risk import skills_on
from app.llm_gateway.lifetime import bind_model_run
from app.llm_gateway.middleware import RouteFallbackMiddleware
from app.tools.risk import unattended_interrupt_policy

logger = logging.getLogger(__name__)

_SHARED_MEMO_READ_ONLY = (
    "## 공유 메모\n"
    "AGENTS.md는 이 에이전트를 쓰는 모든 사람이 함께 보는 메모이며 읽기 전용입니다. "
    "write_file이나 edit_file로 고치려 하지 마세요."
)
_SHARED_MEMO_PROPOSE = (
    " 메모에 남길 내용이 있으면 propose_agent_memo로 제안하세요. "
    "에이전트 소유자가 승인하면 반영됩니다."
)
_STORED_SHELL_INTERRUPT_NAMES = frozenset({"delete", "execute", "execute_in_skill", "shell"})


async def load_refusal_retry(cfg: AgentConfig) -> RefusalRetry:
    """The run's company policy; ``off`` when it cannot be read."""
    try:
        from app.agent_runtime.runtime.shared_memo import memory_session
        from app.models.organization import Tenant

        async with memory_session(None, cfg) as session:
            stored_settings = await session.scalar(
                select(Tenant.settings).where(Tenant.id == cfg.org_context.tenant_id)
            )
        return retry_from_settings(stored_settings)
    except Exception:
        logger.warning("model refusal retry policy load failed", exc_info=True)
        return RefusalRetry()


def stored_interrupt_policy(interrupt_on: dict[str, Any] | None) -> dict[str, Any] | None:
    """A stored policy says which file tools an agent has, not whether they ask: writing a
    file keeps its approval. The shell tools it never offers have nothing to approve."""
    if interrupt_on is None:
        return None
    retained = {
        tool_name: config
        for tool_name, config in interrupt_on.items()
        if tool_name not in _STORED_SHELL_INTERRUPT_NAMES
    }
    return retained or None


async def prepare_runtime_components_impl(
    cfg: AgentConfig,
    *,
    is_trigger_mode: bool,
    include_ask_user: bool,
    include_agent_memory_file: bool,
    timings: dict[str, int] | None = None,
    run_id: str | None = None,
    scope_offload_backend: bool = False,
    bindings: RuntimePreparationBindings,
) -> RuntimeComponents:
    """Build standard or trigger components before Deep Agents graph creation."""
    assert_pre_marker("prepare_runtime_components_impl")
    cfg.agent_skills = skills_on(cfg.tool_risk, cfg.agent_skills)
    from app.skills.intake.evidence import guard_runtime

    if cfg.agent_skills:
        async with bindings.runtime_db_session_factory(cfg.org_context) as runtime_db:
            await guard_runtime(runtime_db, cfg.org_context, cfg.agent_skills)

    from app.chat_recovery.fence import current_main_view, current_run_fence
    from app.marketplace.skill_execution_profiles import SkillReader

    fence = current_run_fence()
    viewer = current_main_view()
    planned = bool(
        fence
        and fence.contract_version == 1
        and fence.skill_policy_mode == "enforce"
        and cfg.run_path == "chat"
        and cfg.room_execution is None
        and not cfg.usage_root_agent_id
    )
    skill_reader = (
        SkillReader(cfg.org_context) if cfg.unplanned_skills else fence if planned else None
    )
    withheld_skills = False
    if skill_reader and cfg.agent_skills:
        from app.marketplace.skill_execution_profiles import checked_mounts

        async with bindings.runtime_db_session_factory(cfg.org_context) as runtime_db:
            checked = await checked_mounts(cfg, skill_reader, runtime_db)
            withheld_skills = len(checked) < len(cfg.agent_skills)
            cfg.agent_skills = checked
    last_mark = bindings.perf_counter()

    def mark_timing(name: str) -> None:
        nonlocal last_mark
        if timings is None:
            return
        now = bindings.perf_counter()
        timings[name] = int((now - last_mark) * 1000)
        last_mark = now

    system_prompt = bindings.system_prompt_with_temporal_context(cfg.model_system_prompt)
    if withheld_skills:
        system_prompt += (
            "\n일부 스킬의 설치 여부와 검사 결과를 확인할 수 없습니다. "
            "해당 스킬이 필요한 경우 사용자에게 설치와 검사 상태를 확인하도록 안내하세요."
        )
    stored_policy = cfg.runtime_policy.source == "stored"
    filesystem_mode = cfg.runtime_policy.effective.filesystem.mode
    if not cfg.room_text_only and (not stored_policy or filesystem_mode == "artifact_write"):
        system_prompt += "\n\n" + bindings.artifact_file_instruction_prompt(cfg.thread_id)
    if include_ask_user and not is_trigger_mode and not cfg.room_text_only:
        system_prompt += "\n\n" + bindings.interactive_tool_instruction_prompt()
    bind_model_run(parse_uuid(cfg.conversation_run_id or run_id))
    if cfg.staged_models is not None:
        cfg.staged_models.claim()
    model_candidates = bindings.build_model_candidates(cfg)
    room_guard = RoomCallGuard.for_config(cfg)
    if room_guard:
        model_candidates = [
            room_candidate(
                room_guard, cfg, candidate, index=getattr(candidate, "_moldy_candidate_index", i)
            )
            for i, candidate in enumerate(model_candidates)
        ]
    model = model_candidates[0]
    mark_timing("model_ms")

    langchain_tools: list[BaseTool] = []
    goal_read_tools: list[BaseTool] = []
    mcp_configs: list[dict[str, Any]] = []
    runtime_tool_configs = bindings.build_skill_dependency_tool_configs(
        agent_skills=cfg.agent_skills or [],
        existing_tool_configs=cfg.tools_config,
        user_id=str(cfg.org_context.user_id),
        agent_id=cfg.agent_id,
        org_id=str(cfg.org_context.org_id),
        tenant_id=str(cfg.org_context.tenant_id),
        evaluation=cfg.provider == "evaluation",
    )
    for tool_config in runtime_tool_configs:
        if tool_config.get("mcp_server_url"):
            mcp_configs.append(tool_config)
            continue
        tool = bindings.create_tool_for_runtime(tool_config)
        if tool is not None:
            langchain_tools.append(tool)
            if readable_goal_tool_configs([tool_config]):
                goal_read_tools.append(tool)

    mode = (
        "refuse" if not include_agent_memory_file else ("raise" if is_trigger_mode else "interrupt")
    )
    installed: bool | None = None
    substitutes = (
        substitute_configs(cfg.connection_skipped, company=cfg.tool_risk)
        if mode == "interrupt"
        else []
    )
    own_substitutes = (
        builtin_substitute_configs(cfg.connection_skipped, company=cfg.tool_risk)
        if mode == "interrupt"
        else []
    )
    held: list[BaseTool] = []
    if substitutes or own_substitutes:
        installed = await pinned_guard(cfg, langchain_tools, mode=mode, run_id=run_id)
        if installed:
            mcp_configs.extend(substitutes)
            held.extend(built_substitutes(own_substitutes, bindings.create_tool_for_runtime))
    for tool in await bindings.build_mcp_tools(mcp_configs):
        (held if connection_requirement(tool) is not None else langchain_tools).append(tool)
    before_builtin_helpers = len(langchain_tools)
    if (
        viewer
        and (main_agent := viewer.main_tool_owner or viewer.main_view) is not None
        and include_agent_memory_file
        and not is_trigger_mode
        and cfg.run_path == "chat"
        and not cfg.independent_job
        and not cfg.room_execution
        and not cfg.usage_root_agent_id
        and cfg.agent_id == str(main_agent)
        and cfg.user_id == str(viewer.tenant.user_id)
        and viewer.matches_thread(cfg, run_id)
    ):
        from app.agent_runtime import moldy_draft_tool, moldy_proposals
        from app.agent_runtime.moldy_platform import NAME, PROMPT, bound_reader
        from app.agent_runtime.prepared_run_tool_inputs import append_main_tools

        if reader := bound_reader(viewer):
            available = append_main_tools(
                langchain_tools,
                reader,
                True,
                cfg.tool_risk,
                main_proposals=True,
                main_draft=True,
                usable=viewer.contract_version == 1 and not cfg.goal_followup,
            )
            if any(origin.name == NAME for origin in available):
                system_prompt += "\n\n" + PROMPT
            if any(origin.name == moldy_draft_tool.DRAFT for origin in available):
                system_prompt += "\n\n" + moldy_draft_tool.PROMPT
            if any(origin.name == moldy_proposals.NAME for origin in available):
                system_prompt += "\n\n" + moldy_proposals.PROMPT
    bindings.append_temporal_tools(langchain_tools)
    bindings.append_e2e_scripted_search_tool(langchain_tools)
    bindings.append_e2e_ui_data_demo_tool(langchain_tools)
    goal_read_tools += [
        tool
        for tool in langchain_tools[before_builtin_helpers:]
        if f"builtin:{tool.name}" in GOAL_READ_BUILTINS
    ]

    memory_write_policy = await bindings.memory_write_policy_for_run(
        cfg,
        is_trigger_mode=is_trigger_mode,
    )
    memory_tools_enabled = cfg.user_id is not None and memory_write_policy != "off"
    governed = memo_governed()
    shared_run = bool(cfg.agent_owner_user_id) and cfg.agent_owner_user_id != cfg.user_id
    memo_proposals = (
        memory_tools_enabled
        and (shared_run or not governed)
        and await memo_proposals_enabled(cfg, None)
    )
    if memory_tools_enabled:
        memory_user_id = cfg.user_id
        assert memory_user_id is not None  # noqa: S101 - narrowed by memory_tools_enabled
        langchain_tools.extend(
            bindings.build_memory_tools(
                context=cfg.org_context,
                agent_id=cfg.agent_id,
                conversation_id=cfg.thread_id,
                is_trigger_mode=is_trigger_mode,
                agent_memo_proposals=memo_proposals,
                run_path=cfg.run_path,
            )
        )
    if include_agent_memory_file and include_ask_user and not is_trigger_mode:
        from app.workflows.chat_tool import workflow_tools_for_run

        langchain_tools.extend(workflow_tools_for_run(cfg, run_id))
        from app.conversation_reference.tools import reference_tools_for_run

        taken = {tool.name for tool in langchain_tools}
        langchain_tools.extend(
            tool for tool in reference_tools_for_run(cfg) if tool.name not in taken
        )
        from app.async_tasks.tools import async_task_tools_for_run

        taken = {tool.name for tool in langchain_tools}
        langchain_tools.extend(
            tool for tool in async_task_tools_for_run(cfg, run_id) if tool.name not in taken
        )
        from app.conversation_messages.tools import send_tools_for_run

        taken = {tool.name for tool in langchain_tools}
        langchain_tools.extend(
            tool for tool in send_tools_for_run(cfg, run_id) if tool.name not in taken
        )
    mark_timing("tools_ms")

    configured_middleware_types = {
        str(config.get("type")) for config in (cfg.middleware_configs or []) if config.get("type")
    }
    rules = effective_rules(cfg)
    filtered_middleware = [
        config
        for config in (cfg.middleware_configs or [])
        if config.get("type") not in bindings.deepagent_builtin_types
        and config.get("type") != "model_retry"
        and not covered_by_guardrails(config, rules)
    ]
    if room_guard is not None:
        from app.agent_runtime.room_auxiliary_models import room_auxiliary_models

        room_models = await room_auxiliary_models(filtered_middleware, cfg, room_guard)
    else:
        room_models = None
    route_options: dict[str, Any] = {}
    if room_models is not None:
        route_options["room_models"] = room_models
    route_options["cfg"] = cfg
    if catalog := await middleware_catalog(cfg, filtered_middleware):
        route_options["catalog"] = catalog
    resolved_middleware = bindings.with_moderation_clients(
        bindings.resolve_middleware_model_params(
            filtered_middleware,
            cfg.provider_api_keys or {},
            base_urls={cfg.provider: cfg.base_url},
            **route_options,
        ),
        cfg,
        **({"room_models": room_models} if room_models is not None else {}),
    )
    middleware = bindings.build_default_reliability_middleware(
        model_candidates,
        configured_types=configured_middleware_types,
        gateway_limits=limits_for(cfg),
    )
    middleware += bindings.build_middleware_instances(resolved_middleware)
    middleware += bindings.get_provider_middleware(cfg.provider)
    middleware.append(PartialStreamMiddleware())
    if len(model_candidates) > 1 or cfg.model_fallback_chain:
        retry = await load_refusal_retry(cfg)
        for item in middleware:
            if isinstance(item, RefusalNoticeMiddleware):
                item.retry_key_missing = len(model_candidates) == 1 and any(
                    "api_key" in entry
                    and not entry["api_key"]
                    and retry.allows(
                        cfg.provider,
                        entry.get("provider"),
                        source_url=cfg.base_url,
                        destination_url=entry.get("base_url"),
                    )
                    for entry in cfg.model_fallback_chain or ()
                )
            elif isinstance(item, RouteFallbackMiddleware):
                item.retry = retry
                item.single_send_model = partial(bindings.single_send_candidate, cfg)
                item.on_resend = partial(
                    record_refusal_resend, cfg.org_context, cfg.thread_id, run_id
                )
    mark_timing("middleware_ms")

    backend = (
        bindings.scoped_runtime_backend(cfg, run_id=run_id)
        if scope_offload_backend
        else bindings.state_backend()
    )

    skills_sources: list[str] | None = None
    document_executor: BaseTool | None = None
    if cfg.agent_skills:
        from app.agent_runtime.runtime_policy import resolve_runtime_policy
        from app.authz.moldy_documents import documents_allowed

        documents = False
        if (
            viewer
            and (planned or viewer.main_view is not None and cfg.unplanned_skills)
            and viewer.matches_thread(cfg, run_id)
            and cfg.runtime_policy == resolve_runtime_policy({"version": 1})
            and cfg.runtime_profile == "standard"
            and not is_trigger_mode
            and cfg.agent_id
            and cfg.user_id == str(viewer.tenant.user_id)
        ):
            async with bindings.runtime_db_session_factory(cfg.org_context) as runtime_db:
                documents = await documents_allowed(
                    runtime_db, viewer.tenant, UUID(cfg.agent_id), cfg.agent_skills
                )
        managed = documents and planned and not cfg.goal_followup and not cfg.goal_context
        scripts_run = not stored_policy or managed

        execute_skills = (scripts_run or documents) and (
            cfg.room_execution is None or settings.skill_sandbox_enabled
        )
        skill_ctx = await finish_then_cancel(
            asyncio.to_thread(
                bindings.build_skill_runtime_context,
                cfg,
                data_dir=bindings.data_dir,
                output_root=bindings.conversation_output_dir,
            )
        )
        if (
            scripts_run
            and cfg.room_execution is None
            and not is_trigger_mode
            and cfg.run_path == "chat"
            and cfg.usage_root_agent_id is None
        ):
            skill_ctx.goal_sandbox_run_id = run_id

        async def check_mounted():
            async with bindings.runtime_db_session_factory(cfg.org_context) as runtime_db:
                await guard_runtime(runtime_db, cfg.org_context, cfg.agent_skills, skill_ctx)
                if skill_reader:
                    from app.marketplace.skill_execution_profiles import check_mounted_access

                    await check_mounted_access(runtime_db, cfg, skill_reader, skill_ctx)
                    if managed and (
                        not skill_ctx.agent_id
                        or not cfg.agent_skills
                        or not await documents_allowed(
                            runtime_db, cfg.org_context, skill_ctx.agent_id, cfg.agent_skills
                        )
                    ):
                        raise PermissionError("document_skill_unavailable")

        await check_mounted()
        from app.agent_runtime.skill_evidence_guard import SkillEvidenceGuard

        evidence_guard = SkillEvidenceGuard(check_mounted)
        middleware.insert(0, evidence_guard)
        skill_ctx.recheck = check_mounted
        if cfg.user_id and execute_skills and scripts_run and not planned:
            async with bindings.runtime_db_session_factory(cfg.org_context) as runtime_db:
                await bindings.resolve_runtime_credentials(skill_ctx, db=runtime_db, cfg=cfg)
            bindings.add_skill_secrets_to_run(skill_ctx, cfg)
        skills_virtual_prefix = (
            f"/runtime/{cfg.thread_id}/agents/{cfg.agent_runtime_name}/skills/"
            if cfg.agent_runtime_name
            else f"/runtime/{cfg.thread_id}/skills/"
        )
        skills_sources = [skills_virtual_prefix]
        if not execute_skills:
            system_prompt += (
                "\n\n## 스킬 사용 규칙\n"
                "스킬을 사용할 때는 반드시 read_file 도구로 SKILL.md를 먼저 읽고 "
                "그 안의 지시를 직접 따르세요. "
                "task의 subagent_type에 스킬 이름을 넣지 마세요. "
                "subagent_type은 task 설명에 표시된 "
                "available subagent types 목록에서 고르세요."
            )
        else:
            executor = bindings.create_skill_execute_tool(skill_ctx)
            if managed:
                evidence_guard.executor = executor
                evidence_guard.owner = fence
            if not scripts_run:
                executor = shown_only(executor, NO_SCRIPT)
            if documents:
                document_executor = executor
            langchain_tools.append(executor)
            if (
                skill_reader
                and settings.skill_image_consent
                and "image-generation" in skill_ctx.descriptors
                and any(
                    s.get("slug") == "image-generation" and s.get("_execution_adapter") == "image"
                    for s in cfg.agent_skills or []
                )
            ):
                from app.skills.execution.skill_images import batch_tool, provider_available

                async with bindings.runtime_db_session_factory(cfg.org_context) as runtime_db:
                    if await provider_available(runtime_db, skill_reader, skill_ctx.agent_id):
                        langchain_tools.append(batch_tool(skill_ctx))
            system_prompt += (
                "\n\n## 스킬 사용 규칙\n"
                "스킬을 사용할 때는 반드시 read_file 도구로 SKILL.md를 먼저 읽고 "
                "그 안의 지시를 직접 따르세요. "
                "스크립트 실행이 필요하면 execute_in_skill을 사용하세요. "
                "task의 subagent_type에 스킬 이름을 넣지 마세요. "
                "subagent_type은 task 설명에 표시된 "
                "available subagent types 목록에서 고르세요.\n"
                "스크립트 실행 후 OUTPUT_FILES에 이미지가 있으면 "
                "![image](/api/conversations/"
                + cfg.thread_id
                + "/files/<파일명>) 형식으로 표시하세요."
            )
        skills_block = bindings.build_skills_prompt(cfg.agent_skills)
        if skills_block:
            skills_block = skills_block.replace("/skills/", skills_virtual_prefix)
            system_prompt += "\n" + skills_block
    manifest_at = len(system_prompt)

    memory_sources: list[str] | None = None
    memo_mounted = not governed and memory_access(cfg.run_path).memo_mount
    if include_agent_memory_file and cfg.agent_id and memo_mounted:
        (bindings.data_dir / "agents" / cfg.agent_id).mkdir(parents=True, exist_ok=True)
        memory_sources = [f"/agents/{cfg.agent_id}/AGENTS.md"]
        system_prompt += (
            "\n\n" + _SHARED_MEMO_READ_ONLY + (_SHARED_MEMO_PROPOSE if memo_proposals else "")
        )

    if memory_tools_enabled:
        system_prompt += "\n\n" + bindings.memory_tool_instruction_prompt(
            user_scope=memory_access("trigger" if is_trigger_mode else cfg.run_path).user_scope
        )

    if include_agent_memory_file:
        cfg.memory_run_id = run_id
        memory_prompt, recalled_memories = await bindings.load_memory_context(cfg)
        if memory_prompt:
            system_prompt += "\n\n" + memory_prompt
        if recalled_memories:
            cfg.recalled_memories = recalled_memories
        if cfg.memory_search_scopes is not None:
            system_prompt += "\n\n" + memory_context.MEMORY_SEARCH_RULES
            langchain_tools.append(
                build_memory_search_tool(
                    context=cfg.org_context,
                    agent_id=cfg.agent_id,
                    scopes=cfg.memory_search_scopes,
                    run_id=run_id,
                )
            )
        if cfg.memory_recalls_placed:
            middleware.append(MemoryRecallMiddleware(cfg.memory_recalls_placed))
        tiers = memory_context.memory_tiers_prompt(
            read_scopes=cfg.memory_search_scopes,
            write_scopes=(
                memory_context.write_scopes(
                    "trigger" if is_trigger_mode else cfg.run_path, cfg.memory_search_scopes
                )
                if memory_tools_enabled
                else None
            ),
            recall=cfg.memory_search_scopes is not None,
            shared_memo=(
                "propose"
                if memo_proposals
                else "read"
                if memo_mounted or "<shared_agent_notes>" in memory_prompt
                else None
            ),
        )
        if tiers:
            system_prompt += "\n\n" + tiers
    if cfg.regeneration_note:
        middleware.append(RegenerationNoteMiddleware(cfg.regeneration_note))

    if stored_policy:
        permissions = bindings.build_stored_filesystem_permissions(
            thread_id=cfg.thread_id,
            agent_id=cfg.agent_id,
            user_id=cfg.user_id,
            selected_skill_slugs=bindings.selected_skill_slugs(cfg.agent_skills),
            agent_runtime_name=cfg.agent_runtime_name,
            include_agent_memory_file=include_agent_memory_file and memo_mounted,
            mode=filesystem_mode,
        )
        langchain_tools = [
            tool
            for tool in langchain_tools
            if tool.name not in STORED_RESERVED_TOOL_NAMES or tool is document_executor
        ]
    else:
        permissions = bindings.build_filesystem_permissions(
            thread_id=cfg.thread_id,
            agent_id=cfg.agent_id,
            user_id=cfg.user_id,
            selected_skill_slugs=bindings.selected_skill_slugs(cfg.agent_skills),
            agent_runtime_name=cfg.agent_runtime_name,
            agent_memory_file=memo_mounted,
        )

    if include_ask_user and not is_trigger_mode:
        from app.agent_runtime.tools.room_question import (
            room_ask_user,
            room_ask_user_with_multiple_choices,
        )
        from app.conversation_gate.room_question_fields import room_question_runtime_enabled

        if not cfg.room_text_only:
            langchain_tools.append(bindings.ask_user_tool)
        elif cfg.room_controls_enabled and room_question_runtime_enabled(cfg.conversation_gate):
            from app.conversation_gate.room_plan import room_write_todos

            if cfg.extended_room_controls:
                langchain_tools.extend((room_ask_user_with_multiple_choices, room_write_todos))
            else:
                langchain_tools.append(room_ask_user)
            from app.agent_runtime.room_peer_tool import RoomPeerTool

            if peer := RoomPeerTool.for_config(cfg):
                langchain_tools.append(peer)
    if cfg.schedule_stop is not None:
        from app.agent_runtime import schedule_stop

        langchain_tools.append(schedule_stop.tool(cfg.schedule_stop, cfg.org_context))
        system_prompt = f"{system_prompt}\n\n{schedule_stop.prompt(cfg.schedule_stop)}"
    langchain_tools.extend(free_substitutes(held, langchain_tools))
    if not is_trigger_mode and not cfg.room_execution:
        from app.team.offers import background_replies, offer_tools

        if offer_tools(cfg, langchain_tools, background=await background_replies(cfg)):
            from app.team.live import TeamModelMiddleware

            middleware.append(TeamModelMiddleware())
    langchain_tools.sort(key=lambda tool: tool.name)
    if include_agent_memory_file:
        manifest = await pinned_tool_manifest(
            cfg,
            run_id,
            partial(
                build_tool_manifest_prompt,
                [*runtime_tool_configs, *own_substitutes],
                langchain_tools,
                tool_risk=cfg.tool_risk,
                model=model,
            ),
        )
        if manifest:
            system_prompt = (
                f"{system_prompt[:manifest_at]}\n\n{manifest}{system_prompt[manifest_at:]}"
            )

    interrupt_on = bindings.build_interrupt_on_policy(
        cfg.middleware_configs,
        langchain_tools,
        include_ask_user=any(tool.name == "ask_user" for tool in langchain_tools),
        is_trigger_mode=False,
    )
    if is_trigger_mode:
        interrupt_on = unattended_interrupt_policy(interrupt_on)
    if stored_policy:
        interrupt_on = stored_interrupt_policy(interrupt_on)
    mark_timing("skills_filesystem_ms")

    if installed is None:
        installed = await pinned_guard(cfg, langchain_tools, mode=mode, run_id=run_id)
    middleware.insert(0, RepeatedStepsGuard())
    middleware = with_connection_guard(
        middleware, cfg, langchain_tools, mode=mode, installed=installed
    )
    if mode == "interrupt":
        await place_subagent_guards(cfg, run_id=run_id)
    middleware = await with_usage_guard(middleware, cfg)
    if room_guard:
        from app.agent_runtime.room_credentials import room_actor_policy

        room_guard.policy = room_actor_policy(cfg)
        middleware.append(room_guard)
    if include_agent_memory_file and (cfg.goal_context or cfg.goal_placed or cfg.goal_followup):
        middleware.append(
            GoalRunMiddleware(
                cfg.thread_id,
                cfg.goal_context,
                automatic=cfg.goal_followup,
                read_tools=goal_read_tools,
                placed=cfg.goal_placed,
                keep_question=cfg.goal_keep_question,
            )
        )
    if include_agent_memory_file and not is_trigger_mode:
        from app.chat_recovery.identity import verify_prepared_recovery_inputs

        await verify_prepared_recovery_inputs(
            cfg,
            system_prompt=system_prompt,
            tools=langchain_tools,
            middleware=middleware,
            interrupts=interrupt_on,
            permissions=permissions,
            write_policy=memory_write_policy,
            memory_sources=memory_sources,
            data_dir=bindings.data_dir,
        )
    return RuntimeComponents(
        model_candidates=model_candidates,
        model=model,
        tools=langchain_tools,
        middleware=middleware,
        system_prompt=system_prompt,
        skills_sources=skills_sources,
        backend=backend,
        memory_sources=memory_sources,
        permissions=permissions,
        interrupt_on=interrupt_on,
        unattended=cfg.unattended_approval or ("block" if is_trigger_mode else None),
    )
