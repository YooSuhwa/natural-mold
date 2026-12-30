"""Stored linked children for the prepared-run adapter (parent Task 10).

Resolved inside ``prepare_inputs(db, run)`` on the caller's locked session:
each child gets its own derived run identity, LLM key and tool configs exactly
like the legacy ``build_subagents_config``; its secrets are collected with the
same ``collect_cfg_secret_values`` over a child ``AgentConfig`` (LLM key,
provider keys, tool/MCP credentials, base-URL userinfo). Shapes the lease
cannot carry fail with ``prepared_run_unsupported:child:<name>:<reason>``.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field

from sqlalchemy.ext.asyncio import AsyncSession

from app.agent_runtime.credential_access import AgentCredentialAccess
from app.agent_runtime.credential_resolution import (
    resolve_llm_api_key_for_agent,
    resolved_llm_credential_id,
    resolved_llm_credential_version,
)
from app.agent_runtime.identity import derive_child_agent_run_identity
from app.agent_runtime.prepared_run_input_builder import PreparedChildSource
from app.agent_runtime.prepared_run_input_policy import (
    configured_middleware_types,
    lease_model_spec_for,
    require_frozen_connections,
    unsupported,
)
from app.agent_runtime.protocol_usage_normalization import InputRate
from app.agent_runtime.room_credentials import room_actor_policy
from app.agent_runtime.run_secrets import collect_cfg_secret_values
from app.agent_runtime.runtime_config import AgentConfig, SpendModel
from app.agent_runtime.runtime_preparation_support import RuntimePreparationBindings
from app.agent_runtime.subagents import (
    _parent_identity_from_config,
    _subagent_description,
    _subagent_system_prompt,
)
from app.authz.runtime_access_planner import child_link_required
from app.error_codes import agent_not_found
from app.llm_gateway.capabilities import catalog_details
from app.models.agent import Agent
from app.services.authorized_runtime import (
    authorized_skills,
    bind_authorized_runtime,
    plan_authorized_runtime,
)


@dataclass
class PreparedChildren:
    children: list[PreparedChildSource] = field(default_factory=list)
    secret_values: set[str] = field(default_factory=set)
    reference_ids: list[str] = field(default_factory=list)
    versions: dict[str, str] = field(default_factory=dict)


async def resolve_prepared_children(
    db: AsyncSession,
    agent: Agent,
    cfg: AgentConfig,
    bindings: RuntimePreparationBindings,
    *,
    is_trigger_mode: bool,
    write_policy: Callable[..., Awaitable[str]],
) -> PreparedChildren:
    """Resolve stored one-hop linked children under the held locks."""

    context = cfg.org_context
    out = PreparedChildren()
    if cfg.room_text_only or agent.is_moldy_managed is True:
        return out
    parent_plan = cfg.access_plan
    links = parent_plan.sub_agent_links if parent_plan is not None else agent.sub_agent_links
    if not links:
        return out
    parent_identity = _parent_identity_from_config(cfg, is_trigger_mode=is_trigger_mode)
    for link in links:
        child = link.sub_agent
        if child is None:
            continue
        if parent_plan is None and (child.user_id, child.org_id, child.tenant_id) != (
            context.user_id,
            context.org_id,
            context.tenant_id,
        ):
            raise agent_not_found()
        identity = derive_child_agent_run_identity(parent_identity, child)
        subject = f"child:{identity.runtime_name}:"
        if child.model is None:
            raise unsupported(f"{subject}child_model_missing")
        plan = await plan_authorized_runtime(
            child,
            context=context,
            identity=identity,
            root=False,
            parent_required=child_link_required(parent_plan, link),
        )
        if authorized_skills(plan):
            raise unsupported(f"{subject}child_skills")
        configured = configured_middleware_types(
            child.middleware_configs, bindings.deepagent_builtin_types
        )
        if configured:
            raise unsupported(f"{subject}middleware:{configured[0]}")
        if bindings.get_provider_middleware(child.model.provider):
            raise unsupported(f"{subject}provider_middleware:{child.model.provider}")
        from app.llm_gateway.registry import apply_bindings, resolve_chat_key

        api_key, registered = await resolve_chat_key(
            db,
            child,
            AgentCredentialAccess(context, identity),
            resolve_llm_api_key_for_agent,
        )
        child_credential_id = resolved_llm_credential_id()
        child_credential_version = resolved_llm_credential_version()
        child_runtime = await bind_authorized_runtime(
            plan, path="subagent", db=db, identity=identity, conversation_id=cfg.thread_id
        )
        cfg.add_connection_skipped(child_runtime.connection_skipped)
        tool_configs = child_runtime.tools_config
        require_frozen_connections(tool_configs, excluded=bool(plan.excluded), subject=subject)
        child_cfg = AgentConfig(
            org_context=context,
            provider=child.model.provider,
            model_name=child.model.model_name,
            api_key=api_key,
            base_url=child.model.base_url,
            system_prompt="",
            tools_config=tool_configs,
            thread_id=cfg.thread_id,
            runtime_policy=cfg.runtime_policy,
            agent_id=str(child.id),
            user_id=str(child.user_id),
            provider_api_keys={child.model.provider: api_key} if api_key is not None else None,
            model_id=str(child.model.id),
            model_catalog=catalog_details(child.model),
            model_params=child.model_params,
            middleware_configs=child.middleware_configs,
            context_window=child.model.context_window,
            llm_credential_id=str(child.llm_credential_id) if child.llm_credential_id else None,
            agent_owner_user_id=str(identity.agent_owner_user_id),
            caller_user_id=str(identity.caller_user_id) if identity.caller_user_id else None,
            credential_subject_user_id=str(identity.credential_subject_user_id),
            identity_mode=identity.identity_mode,
            agent_runtime_name=identity.runtime_name,
            model_default_credential_id=(
                str(child.model.default_credential_id)
                if child.model.default_credential_id
                else None
            ),
            resolved_model_credential_id=child_credential_id,
            resolved_model_credential_version=child_credential_version,
            run_path="subagent",
        )
        apply_bindings(child_cfg, registered)
        from app.authz.execution_mode import available as contract_available
        from app.authz.execution_pins import credential_pins

        cfg.child_spend_models[identity.runtime_name] = SpendModel(
            child.model.id,
            InputRate.of(
                child.model.cost_per_input_token,
                cache_read=child.model.cost_per_cache_read_token,
                cache_write=child.model.cost_per_cache_write_token,
            ),
            float(child.model.cost_per_output_token)
            if child.model.cost_per_output_token is not None
            else None,
            agent_id=child.id,
            credentials=credential_pins(child_cfg)
            if contract_available(context.tenant_id, context.org_id)
            else (),
        )
        policy = await write_policy(child_cfg, db, is_trigger_mode=is_trigger_mode)
        if policy != "off":
            raise unsupported(f"{subject}memory_tools")
        out.secret_values |= collect_cfg_secret_values(child_cfg)
        if child.llm_credential_id:
            out.reference_ids.append(f"llm_credential:{child.llm_credential_id}")
        updated = child.updated_at.isoformat() if child.updated_at else ""
        out.versions[f"child:{child.id}:updated_at"] = updated
        out.children.append(
            PreparedChildSource(
                room_actor_policy=room_actor_policy(child_cfg) if cfg.room_execution else None,
                runtime_name=identity.runtime_name,
                agent_id=child.id,
                display_name=child.name,
                description=_subagent_description(child),
                base_prompt=_subagent_system_prompt(child),
                model=lease_model_spec_for(child_cfg, subject=subject),
                tool_configs=tuple(tool_configs),
                middleware_configs=tuple(child.middleware_configs or ()),
            )
        )
    return out
