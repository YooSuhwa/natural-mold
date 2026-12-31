"""Lease preparation adapter: ``prepare_inputs(db, run)`` for prepared runs (Task 10).

``PreparedRunResolver`` is the resolver ``materialize_and_activate`` invokes
after it has locked the queued run. It refuses to run unless the transaction's
execution proof holds that run's Run/Conversation locks, re-enters the agent
tree through ``load_agent_tree_for_execution`` (no lock SQL inside the proof;
any agent outside the proof is denied) and requires the Agent-lifecycle lock
for the root and every linked child. Every lookup then reads through that same
locked session: the existing ``AgentConfig`` path (``resolve_config``; chat
default = ``resolve_agent_context`` without legacy child compilation), the
root/child ``LeaseModelSpec`` (never the shared model cache), stored linked
children (``prepared_run_children``), the memory write policy and memory
prompt, and the snapshot inputs (``prepared_run_input_builder``). Unsupported
shapes fail with ``prepared_run_unsupported:<reason>`` before the marker.

After the call ``execution_cfg`` holds a secret-stripped copy of the config
for Langfuse/cost metadata only; it is never used to prepare anything.
"""

from __future__ import annotations

import dataclasses
import uuid
from collections.abc import Awaitable, Callable, Collection, Sequence
from dataclasses import dataclass
from functools import partial
from pathlib import Path
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.agent_runtime.memory_paths import origin_run_path
from app.agent_runtime.message_utils import RuntimeMessage
from app.agent_runtime.prepared_run_input_builder import (
    PreparedRunSources,
    build_preparation_inputs,
)
from app.agent_runtime.prepared_run_input_policy import (
    lease_model_spec_for,
    require_lease_supported,
    unsupported,
)
from app.agent_runtime.prepared_run_inputs import PreparationInputs
from app.agent_runtime.room_text_surface import configure_room_text
from app.agent_runtime.runtime.memory_context import (
    load_memory_context_in,
    memory_write_policy_in,
)
from app.agent_runtime.runtime_config import AgentConfig, runtime_data_dir
from app.agent_runtime.runtime_preparation_bindings import _runtime_preparation_bindings
from app.agent_runtime.runtime_preparation_support import RuntimePreparationBindings
from app.authz.agent_execution_scope import AgentExecutionTarget, load_agent_tree_for_execution
from app.authz.execution_lock_cursor import LockClass
from app.authz.org_context import OrgContext
from app.authz.organization_execution_proof import execution_scope, live_proof
from app.authz.room_execution_context import RoomExecutionContext
from app.chat_recovery.fence import APPROVAL_STEP_KEY
from app.child_tasks.persistence import has_open_child_tasks
from app.credentials import connection_requirements as requirements
from app.credentials.run_resolution import connections_strict
from app.dependencies import CurrentUser
from app.error_codes import agent_not_found
from app.feature_settings import child_instructions_allowed
from app.guardrails.approval import has_approval_rules
from app.guardrails.pinning import admission_policy_for_run, run_guardrails
from app.guardrails.run import effective_rules, guardrail_versions
from app.models.conversation_run import ConversationRun
from app.services import chat_service
from app.services.chat.attachment_inputs import conversation_has_attachments
from app.services.chat.document_inputs import previous_documents
from app.services.connection_resume import resume_left_out
from app.services.conversation_agent_context import resolve_agent_context
from app.services.prepared_run_children import resolve_prepared_children
from app.services.run_feature_settings import configure_run_steering
from app.services.run_model_routing import routed_model_id

ResolveConfig = Callable[[AsyncSession, ConversationRun], Awaitable[AgentConfig]]


def chat_config_resolver(
    user: CurrentUser, context: OrgContext, *, checkpoint_id: str | None = None
) -> ResolveConfig:
    """The chat/queue ``AgentConfig`` path, minus legacy child compilation."""

    async def resolve(db: AsyncSession, run: ConversationRun) -> AgentConfig:
        origin = await origin_run_path(db, run)
        gate = (
            admission_policy_for_run(run.metadata_json, context.tenant_id)
            if isinstance(context, RoomExecutionContext)
            else None
        )
        from app.authz.connection_pins import pinned_profiles, run_profiles

        with pinned_profiles(await run_profiles(db, run)):
            cfg = await resolve_agent_context(
                db,
                run.conversation_id,
                user,
                context=context,
                checkpoint_id=checkpoint_id,
                contract_chat=run.execution_contract_version == 1,
                include_subagents=False,
                routed_model_id=await routed_model_id(db, run.id),
                room_text_policy=gate if gate is not None and gate.surface == "room_text" else None,
            )
        from app.services.conversation_goal_worker import configure_goal_runtime
        from app.services.regeneration_resume import continue_regeneration

        await configure_goal_runtime(db, run, cfg)
        cfg = await continue_regeneration(db, run, cfg)
        cfg.run_path = origin
        configure_run_steering(run, cfg)
        return cfg

    return resolve


@dataclass(frozen=True, slots=True)
class MemoryReads:
    """Memory policy/context reads bound to the resolver's locked session."""

    write_policy: Callable[..., Awaitable[str]] = memory_write_policy_in
    context: Callable[..., Awaitable[tuple[str, list[dict[str, Any]]]]] = load_memory_context_in


@dataclass(frozen=True, slots=True)
class PreparedRunRequest:
    context: OrgContext
    resolve_config: ResolveConfig
    run_root_base: Path
    messages_history: Sequence[RuntimeMessage] = ()
    is_trigger_mode: bool = False
    team_split: bool = False


def _require_locked(
    db: AsyncSession, run: ConversationRun, agent_ids: Collection[uuid.UUID], context: OrgContext
) -> None:
    proof = live_proof(db)
    if (
        proof is None
        or proof.scope != execution_scope(context)
        or not proof.cursor.holds(LockClass.RUN, run.id)
        or not proof.cursor.holds(LockClass.CONVERSATION, run.conversation_id)
        or not all(proof.cursor.holds(LockClass.AGENT_LIFECYCLE, a) for a in agent_ids)
    ):
        raise unsupported("inputs_unlocked")


def _execution_metadata(cfg: AgentConfig, display_names: dict[str, str]) -> AgentConfig:
    from app.authz.execution_mode import available
    from app.authz.execution_pins import credential_pins

    input_rate, output_rate = cfg.stream_token_rates
    metadata = dataclasses.replace(
        cfg,
        cost_per_input_token=input_rate,
        cost_per_output_token=output_rate,
        api_key=None,
        base_url=None,
        provider_api_keys=None,
        tools_config=[],
        model_fallback_chain=None,
        subagents_config=None,
        subagent_display_names=display_names or None,
        secret_values=set(),
    )
    if available(cfg.org_context.tenant_id, cfg.org_context.org_id):
        metadata.execution_credentials = credential_pins(cfg)
    return metadata


class PreparedRunResolver:
    """Callable ``prepare_inputs(db, run)`` for ``materialize_and_activate``."""

    def __init__(
        self,
        request: PreparedRunRequest,
        *,
        bindings: Callable[[], RuntimePreparationBindings] | None = None,
        memory: MemoryReads | None = None,
    ) -> None:
        self._request = request
        self._bindings = bindings or _runtime_preparation_bindings
        self._memory = memory or MemoryReads()
        self.execution_cfg: AgentConfig | None = None

    async def __call__(self, db: AsyncSession, run: ConversationRun) -> PreparationInputs:
        request = self._request
        if run.agent_id is None:
            raise agent_not_found()
        _require_locked(db, run, (run.agent_id,), request.context)
        room = isinstance(request.context, RoomExecutionContext)
        if isinstance(request.context, RoomExecutionContext) and (
            request.context.run_id != run.id
            or request.context.conversation_id != run.conversation_id
            or request.context.agent_id != run.agent_id
            or request.is_trigger_mode
        ):
            raise agent_not_found()
        executable = await load_agent_tree_for_execution(
            db, AgentExecutionTarget(run.agent_id, request.context, run=True)
        )
        left_out = await resume_left_out(db, run.id) if run.source == "resume" else None
        with connections_strict(left_out):
            cfg = await request.resolve_config(db, run)
        if (room or cfg.room_execution) and (
            cfg.org_context != request.context or cfg.run_path != "chat"
        ):
            raise agent_not_found()
        bindings = self._bindings()
        trigger = request.is_trigger_mode
        isolated = False
        if cfg.independent_job:
            from app.models.agent import Agent

            isolated = bool(
                await db.scalar(select(Agent.is_moldy_managed).where(Agent.id == run.agent_id))
            )
        write_policy = (
            "off" if isolated else await self._memory.write_policy(cfg, db, is_trigger_mode=trigger)
        )
        team_memory = bool(
            request.team_split
            and write_policy in ("ask", "auto")
            and cfg.user_id == str(request.context.user_id)
            and cfg.agent_id == str(run.agent_id)
            and str(cfg.thread_id) == str(run.conversation_id)
            and cfg.org_context == request.context
            and cfg.run_path == "chat"
            and not (trigger or room or cfg.independent_job)
            and run.execution_contract_version == 1
            and run.source == "chat"
            and run.run_source == "CHAT"
        )
        require_lease_supported(
            cfg,
            builtin_types=bindings.deepagent_builtin_types,
            provider_middleware=bindings.get_provider_middleware(cfg.provider),
            memory_write_policy=write_policy,
            team_memory=team_memory,
        )
        if await conversation_has_attachments(
            db, conversation_id=run.conversation_id, context=request.context
        ):
            raise unsupported("attachment_input")
        if (cfg.attachment_inputs is not None and cfg.attachment_inputs.files) or (
            not room and await previous_documents(db, request.context, run.conversation_id)
        ):
            raise unsupported("document_input")
        pinned = await run_guardrails(
            db,
            run,
            tenant_id=request.context.tenant_id,
            agent_id=run.agent_id,
            runtime_profile=cfg.runtime_profile,
        )
        cfg.guardrail_rules, cfg.tool_risk = pinned.rules, pinned.tool_risk
        cfg.legacy_document_approval = pinned.legacy_document_approval
        cfg.conversation_gate = (
            pinned.conversation_gate if cfg.run_path in {"chat", "channel"} else None
        )
        configure_room_text(cfg)
        if cfg.room_controls_enabled and (room_context := cfg.room_execution) is not None:
            from app.agent_runtime.room_clock_approval import bind_run_clock, selected_clock_id
            from app.agent_runtime.room_news_connection import (
                configure_room_news,
                selected_room_news,
            )
            from app.agent_runtime.room_peer_tool import (
                bind_run_peers,
                configure_room_peers,
                peer_target_stamp,
            )
            from app.services.room_run_news_selection import bind_configured_room_news

            await configure_room_peers(db, cfg)
            bind_run_peers(run, peer_target_stamp(room_context.tenant_id, cfg.room_peer_targets))
            await configure_room_news(db, cfg)
            news = selected_room_news(cfg.tools_config)
            await bind_configured_room_news(db, run, room_context, news)
            if news is not None:
                raise unsupported("middleware:connection_guard")
            bind_run_clock(run, selected_clock_id(cfg.tools_config))
        cfg.guardrail_resolved = True
        rules = effective_rules(cfg)
        if has_approval_rules(rules):
            raise unsupported("guardrail_policy")
        model = lease_model_spec_for(cfg)
        if model.gateway is not None and model.gateway.fallbacks:
            from app.agent_runtime.runtime.model_refusal import retry_from_settings
            from app.guardrails.refusal_audit import record_refusal_resend
            from app.models.organization import Tenant

            stored = await db.scalar(
                select(Tenant.settings).where(Tenant.id == cfg.org_context.tenant_id)
            )
            retry = retry_from_settings(stored)
            if retry.mode != "off":
                model = dataclasses.replace(
                    model,
                    gateway=dataclasses.replace(
                        model.gateway,
                        refusal=retry,
                        on_resend=partial(
                            record_refusal_resend, cfg.org_context, cfg.thread_id, str(run.id)
                        ),
                    ),
                )
        conversation = await chat_service.get_owned_conversation_with_agent(
            db, run.conversation_id, request.context
        )
        if conversation is None or conversation.agent is None:
            raise agent_not_found()
        agent = conversation.agent
        _require_locked(
            db,
            run,
            {agent.id, *(link.sub_agent_id for link in agent.sub_agent_links)},
            request.context,
        )
        with connections_strict(left_out):
            resolved = await resolve_prepared_children(
                db,
                agent,
                cfg,
                bindings,
                is_trigger_mode=trigger,
                write_policy=self._memory.write_policy,
            )
        cfg.secret_values |= resolved.secret_values
        requirements.record_skipped(run, cfg.connection_skipped)
        allow_past = cfg.past_conversations
        cfg.past_conversations = False
        cfg.async_subagents = ()
        cfg.conversation_messages = False
        refs = [f"llm_credential:{cfg.llm_credential_id}"] if cfg.llm_credential_id else []
        track_child_tasks = False
        if resolved.children and cfg.run_path == "chat" and not trigger and not room:
            track_child_tasks = await child_instructions_allowed(db, request.context) or (
                run.source == "resume"
                and run.parent_run_id is not None
                and await has_open_child_tasks(
                    db, context=request.context, conversation_id=run.conversation_id
                )
            )
        from app.team.offers import prepared_agents

        team = (
            await prepared_agents(
                db, cfg, [child.agent_id for child in resolved.children if child.agent_id]
            )
            if track_child_tasks
            and run.execution_contract_version == 1
            and run.source == "chat"
            and run.run_source == "CHAT"
            else {}
        )
        if (
            cfg.independent_job
            and run.execution_contract_version == 1
            and (run.source == "start" or "team_reply_resume" in (run.metadata_json or {}))
        ):
            from app.team.independent import prepared_members

            team = await prepared_members(db, request.context, run)
        if "team_reply_resume" in (run.metadata_json or {}) and not team:
            from app.team.access import deny

            raise deny()
        if team_memory:
            from app.agent_runtime.runtime.shared_memo import memo_proposals_enabled

            if not team or await memo_proposals_enabled(cfg, db):
                raise unsupported("memory_tools")
        cfg.memory_run_id = str(run.id)
        memory_prompt, recalled = ("", []) if isolated else await self._memory.context(cfg, db)
        if isolated:
            cfg.memory_search_scopes = None
            cfg.memory_recall_block = None
            cfg.memory_recalls_placed = ()
        read_scopes = cfg.memory_search_scopes
        cfg.memory_search_scopes = None
        from app.agent_runtime.runtime.memory_context import memory_tiers_prompt

        tiers = memory_tiers_prompt(
            read_scopes=read_scopes,
            write_scopes=None,
            recall=read_scopes is not None,
            search=False,
            shared_memo="read" if "<shared_agent_notes>" in memory_prompt else None,
        )
        if tiers:
            memory_prompt = f"{memory_prompt}\n\n{tiers}" if memory_prompt else tiers
        cfg.recalled_memories = recalled or None
        names = {child.runtime_name: child.display_name for child in resolved.children}
        self.execution_cfg = _execution_metadata(cfg, names)
        references = None
        if team and allow_past and not cfg.independent_job:
            from app.conversation_reference.queries import ReferenceScope, pin_references

            references = await pin_references(
                db, ReferenceScope(request.context, agent.id, run.conversation_id, run_id=run.id)
            )
        from app.agent_runtime.basic_tools import basic_tools_scope
        from app.services.moldy_platform import authorized_source, read
        from app.services.tool_request_plan import MAIN_VIEW

        meta = run.metadata_json or {}
        view = meta.get(MAIN_VIEW) is True
        main_shown = view or meta.get("moldy_main_tools_v1") is True
        asked = run.execution_contract_version == 1 and not cfg.goal_followup
        with basic_tools_scope(run.metadata_json):
            prepared = build_preparation_inputs(
                PreparedRunSources(
                    main_draft=main_shown,
                    main_proposals=main_shown,
                    main_tools=main_shown,
                    main_usable=asked,
                    main_read=read
                    if (
                        (view or meta.get("moldy_platform_read") and authorized_source(run))
                        and run.run_source == "CHAT"
                        and (asked or view)
                        and not (trigger or room or cfg.independent_job)
                        and any(
                            item.id == run.agent_id and item.is_moldy_managed
                            for item in executable.agents
                        )
                    )
                    else None,
                    references=references,
                    team_memory=write_policy if team_memory else None,
                    cfg=cfg,
                    model=model,
                    messages_history=request.messages_history,
                    data_dir=runtime_data_dir(),
                    run_root=request.run_root_base / str(run.id),
                    children=tuple(resolved.children),
                    memory_prompt=memory_prompt,
                    is_trigger_mode=trigger,
                    track_child_tasks=track_child_tasks,
                    team_agents=frozenset(team),
                    secret_reference_ids=(*refs, *resolved.reference_ids),
                    versions={
                        "agent_updated_at": agent.updated_at.isoformat()
                        if agent.updated_at
                        else "",
                        "runtime_policy_hash": cfg.runtime_policy.policy_hash,
                        **guardrail_versions(rules, cfg.tool_risk),
                        **(
                            {"conversation_gate": cfg.conversation_gate.version}
                            if cfg.conversation_gate
                            else {}
                        ),
                        **resolved.versions,
                        **{f"team:{k}": str(v) for k, v in team.items()},
                    },
                    run_id=str(run.id),
                ),
                bindings=bindings,
            )
        from app.authz.connection_pins import remember_profiles

        remember_profiles(run, cfg.tools_config)
        if prepared.team_split:
            run.metadata_json = {**(run.metadata_json or {}), APPROVAL_STEP_KEY: True}
        return prepared
