from __future__ import annotations

import uuid
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from app.agent_runtime.credential_access import AgentCredentialAccess
from app.agent_runtime.credential_resolution import (
    resolve_llm_api_key_for_agent,
    resolved_llm_credential_id,
    resolved_llm_credential_version,
)
from app.agent_runtime.identity import (
    AgentRunIdentity,
    AgentRunSource,
    derive_child_agent_run_identity,
    make_agent_runtime_name,
)
from app.agent_runtime.run_secrets import collect_cfg_secret_values
from app.agent_runtime.runtime_component_builder import (
    _MOLDY_ACTOR_ID_KEY,
    _prepare_runtime_components,
)
from app.agent_runtime.runtime_config import AgentConfig
from app.agent_runtime.runtime_hydration_guard import assert_pre_marker
from app.authz.agent_execution_scope import AgentExecutionTarget, require_executable_agent_tree
from app.error_codes import agent_not_found
from app.feature_settings import child_instructions_allowed
from app.guardrails.tool_risk import skills_on
from app.models.agent import Agent
from app.services import chat_service
from app.tools.keys import agent_ref


def _uuid_from_config(value: str | None, *, fallback: str | None = None) -> uuid.UUID:
    raw = value or fallback
    if not raw:
        raise ValueError("parent AgentConfig is missing identity fields")
    return uuid.UUID(str(raw))


def _parent_identity_from_config(
    cfg: AgentConfig,
    *,
    is_trigger_mode: bool,
) -> AgentRunIdentity:
    agent_id = _uuid_from_config(cfg.agent_id)
    owner_user_id = _uuid_from_config(cfg.agent_owner_user_id, fallback=cfg.user_id)
    caller_user_id = uuid.UUID(str(cfg.caller_user_id)) if cfg.caller_user_id else None
    credential_subject_user_id = _uuid_from_config(
        cfg.credential_subject_user_id,
        fallback=cfg.user_id,
    )
    runtime_name = cfg.agent_runtime_name or make_agent_runtime_name(agent_id)
    return AgentRunIdentity(
        agent_id=agent_id,
        agent_owner_user_id=owner_user_id,
        caller_user_id=caller_user_id,
        credential_subject_user_id=credential_subject_user_id,
        identity_mode=cfg.identity_mode or "fixed",
        runtime_name=runtime_name,
        source=_child_source(cfg, is_trigger_mode=is_trigger_mode),
    )


def _child_source(cfg: AgentConfig, *, is_trigger_mode: bool) -> AgentRunSource:
    """A child keeps its root's source; a workflow step's children stay ``workflow``."""
    if cfg.room_execution is not None:
        return cfg.room_execution.root_source
    if cfg.run_path == "api":
        return AgentRunSource.CHANNEL
    if cfg.run_path == "chat" and is_trigger_mode:
        # Older trigger configs used the default chat path and set only invoke mode.
        return AgentRunSource.TRIGGER
    return AgentRunSource.require(cfg.run_path)


def _subagent_description(agent: Agent) -> str:
    pieces = [f"Display name: {agent.name}."]
    if agent.description:
        pieces.append(f"Role: {agent.description}")
    pieces.append(
        "Use this subagent when the parent task matches this role. "
        "Return one concise final report to the parent agent."
    )
    return "\n".join(pieces)


def _subagent_system_prompt(agent: Agent) -> str:
    return (
        chat_service.build_effective_prompt(agent)
        + "\n\n"
        + "You are running as an ephemeral subagent. "
        + "Complete the delegated task autonomously and return one final report. "
        + "If required information is missing, state exactly what the parent should ask the user."
    )


async def build_subagents_config(
    parent_agent: Agent,
    *,
    db: AsyncSession,
    parent_cfg: AgentConfig,
    is_trigger_mode: bool,
) -> tuple[list[dict[str, Any]], dict[str, str]]:
    """Convert one-hop linked child agents into Deep Agents SubAgent specs.

    Legacy (unleased) path only: a prepared lease runs the children I15
    compiled before the marker, so reaching this after the marker (child
    hydration) fails closed with ``post_marker_hydration_denied``.
    """

    assert_pre_marker("build_subagents_config")
    snapshot = await require_executable_agent_tree(
        db,
        AgentExecutionTarget(parent_agent.id, parent_cfg.org_context, run=True),
    )
    if not snapshot.edges:
        return [], {}
    parent_identity = _parent_identity_from_config(parent_cfg, is_trigger_mode=is_trigger_mode)
    loaded = await chat_service.get_run_agent_with_tools(
        db, parent_agent.id, parent_cfg.org_context
    )
    if loaded is None:
        raise agent_not_found()
    subagents: list[dict[str, Any]] = []
    display_names: dict[str, str] = {}

    plan = parent_cfg.access_plan  # F-06: the links the parent's run may bind
    company = parent_cfg.tool_risk
    # The access plan can come from an earlier session. Keep its authorization
    # decisions, but bind children from the tree loaded under the current locks.
    links = loaded.sub_agent_links
    if plan is not None:
        allowed = {link.sub_agent_id for link in plan.sub_agent_links}
        links = [link for link in links if link.sub_agent_id in allowed]
    tracked_conversation = None
    if (
        links
        and parent_cfg.run_path == "chat"
        and not is_trigger_mode
        and not parent_cfg.room_execution
    ):
        from app.child_tasks.persistence import has_open_child_tasks
        from app.guardrails.events import parse_uuid

        conversation_id = parse_uuid(parent_cfg.thread_id)
        if conversation_id and (
            await child_instructions_allowed(db, parent_cfg.org_context)
            or await has_open_child_tasks(
                db, context=parent_cfg.org_context, conversation_id=conversation_id
            )
        ):
            tracked_conversation = conversation_id
    for link in links:
        child = link.sub_agent
        if child is None:
            continue
        context = parent_cfg.org_context
        if plan is None and (child.user_id, child.org_id, child.tenant_id) != (
            context.user_id,
            context.org_id,
            context.tenant_id,
        ):
            raise agent_not_found()
        if company is not None and company.switched_off(agent_ref(child.id, child.name)):
            continue  # the company switched this agent off as a sub-agent (plan 3.8)
        if child.model is None:
            raise ValueError(f"linked subagent {child.id} has no model bound")

        child_identity = derive_child_agent_run_identity(parent_identity, child)
        child_api_key = await resolve_llm_api_key_for_agent(
            db,
            child,
            AgentCredentialAccess(parent_cfg.org_context, child_identity),
        )
        child_credential_id = resolved_llm_credential_id()
        child_credential_version = resolved_llm_credential_version()
        child_runtime = await chat_service.prepare_authorized_runtime(
            child,
            path="subagent",
            context=parent_cfg.org_context,
            db=db,
            identity=child_identity,
            conversation_id=parent_cfg.thread_id,
            root=False,
        )
        child_cfg = AgentConfig(
            org_context=parent_cfg.org_context,
            provider=child.model.provider,
            model_name=child.model.model_name,
            api_key=child_api_key,
            base_url=child.model.base_url,
            system_prompt=_subagent_system_prompt(child),
            tools_config=child_runtime.tools_config,
            access_plan=child_runtime.plan,
            thread_id=parent_cfg.thread_id,
            runtime_policy=parent_cfg.runtime_policy,
            model_params=child.model_params,
            middleware_configs=child.middleware_configs,
            agent_skills=skills_on(company, child_runtime.agent_skills) or None,
            agent_id=str(child.id),
            agent_name=child.name,
            provider_api_keys={child.model.provider: child_api_key} if child_api_key else None,
            context_window=child.model.context_window,
            user_id=str(child.user_id),
            model_id=str(child.model.id),
            llm_credential_id=(str(child.llm_credential_id) if child.llm_credential_id else None),
            agent_owner_user_id=str(child_identity.agent_owner_user_id),
            caller_user_id=(
                str(child_identity.caller_user_id) if child_identity.caller_user_id else None
            ),
            credential_subject_user_id=str(child_identity.credential_subject_user_id),
            identity_mode=child_identity.identity_mode,
            agent_runtime_name=child_identity.runtime_name,
            usage_root_agent_id=parent_cfg.usage_root_agent_id or parent_cfg.agent_id,
            model_default_credential_id=(
                str(child.model.default_credential_id)
                if child.model.default_credential_id
                else None
            ),
            resolved_model_credential_id=child_credential_id,
            resolved_model_credential_version=child_credential_version,
            run_path="subagent",
        )
        # ADR-021 H1 — fold the child's eager secrets (LLM key, tool/MCP creds,
        # base_url userinfo) into the PARENT run set so a subagent's injected
        # credentials are masked in the shared run's trace egress. We mutate the
        # parent set in place; callers that later re-assign ``cfg.secret_values``
        # do so via ``.update(...)`` (not ``=``), preserving this union.
        parent_cfg.secret_values.update(collect_cfg_secret_values(child_cfg))

        components = await _prepare_runtime_components(
            child_cfg,
            is_trigger_mode=is_trigger_mode,
            include_ask_user=False,
            include_agent_memory_file=False,
            scope_offload_backend=False,
        )

        spec: dict[str, Any] = {
            "name": child_identity.runtime_name,
            "description": _subagent_description(child),
            "system_prompt": components.system_prompt,
            "model": components.model,
            "tools": components.tools,
            _MOLDY_ACTOR_ID_KEY: child_identity.agent_id,
        }
        if components.middleware:
            spec["middleware"] = components.middleware
        if tracked_conversation is not None:
            # Only a DB-linked child with its own verified actor can receive targeted input.
            from app.agent_runtime.delegated_child_control import ChildTaskLifecycle

            lifecycle = ChildTaskLifecycle(
                context=parent_cfg.org_context,
                conversation_id=tracked_conversation,
                child_agent_id=child.id,
                role=child_identity.runtime_name,
            )
            spec["middleware"] = [lifecycle.middleware(), *spec.get("middleware", [])]
        if components.skills_sources is not None:
            spec["skills"] = components.skills_sources
        if components.permissions:
            spec["permissions"] = components.permissions
        if components.interrupt_on is not None:
            spec["interrupt_on"] = components.interrupt_on

        subagents.append(spec)
        display_names[child_identity.runtime_name] = child.name

    return subagents, display_names
