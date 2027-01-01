"""What a new run of an agent would tell its model, and the tools it would give it.

It is put together for the person who looks by the functions that a run itself uses, and read
only: no run is made, no token is refreshed, no MCP server is reached and nothing is saved. A
chat run takes one of three ways (``services/prepared_conversation_start.py``), and each has
tools of its own: an ``ordinary`` run, a ``lease`` whose inputs are frozen before it starts, and
a ``split`` lease that shares its work out to linked agents.
"""

from __future__ import annotations

import uuid
from collections.abc import Sequence
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Literal, cast

from deepagents.middleware.filesystem import FilesystemMiddleware
from langchain_core.tools import BaseTool
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.agent_runtime.credential_resolution import _allows_keyless_dev_model
from app.agent_runtime.identity import (
    AgentRunSource,
    derive_child_agent_run_identity,
    make_agent_runtime_name,
    resolve_agent_run_identity,
)
from app.agent_runtime.lease_model_factory import LeaseModelSpec
from app.agent_runtime.middleware_registry import (
    DEEPAGENT_BUILTIN_TYPES,
    MIDDLEWARE_REGISTRY,
    build_middleware_instances,
    get_provider_middleware,
)
from app.agent_runtime.prepared_run_input_builder import (
    PreparedRunSources,
    _refuse_unattended_approvals,
    _write_allowed,
)
from app.agent_runtime.prepared_run_input_policy import (
    PreparedRunUnsupportedError,
    configured_middleware_types,
    has_live_chat_tools,
    lease_model_spec,
    needs_execution_receipt,
    require_lease_supported,
)
from app.agent_runtime.prepared_run_tool_inputs import prepared_tool_set
from app.agent_runtime.runtime.instructions import run_instructions, with_rule, with_services
from app.agent_runtime.runtime.memory_context import (
    load_memory_context_in,
    memory_write_policy_in,
    shared_memo_access,
    write_scopes,
)
from app.agent_runtime.runtime.shared_memo import memo_governed, memo_proposals_enabled
from app.agent_runtime.runtime_agent_builder import (
    _MOLDY_FILESYSTEM_TOOL_NAMES,
    _stored_filesystem_tool_names,
)
from app.agent_runtime.runtime_config import OrganizationChatConfig, runtime_data_dir
from app.agent_runtime.runtime_preparation_bindings import _runtime_preparation_bindings
from app.agent_runtime.runtime_subagent_normalization import _MOLDY_ACTOR_ID_KEY
from app.agent_runtime.skill_tool_dependencies import build_skill_dependency_tool_configs
from app.agent_runtime.subagents import _subagent_description
from app.agent_runtime.tool_factory import create_tool_for_runtime
from app.agent_runtime.tool_manifest import PlannedTools, build_services_prompt, planned_tools
from app.agent_runtime.tools.memory import build_memory_search_tool, build_memory_tools
from app.authz.execution_mode import available, enroll_new_chat
from app.authz.org_context import OrgContext
from app.authz.runtime_access_planner import child_link_required
from app.authz.service import AuthzService
from app.authz.tool_definitions import DefinitionPin
from app.chat_recovery.identity import child_runtime_pin, recovery_runtime_digest
from app.config import settings
from app.conversation_gate.model_middleware import PLACEHOLDER_GUIDANCE
from app.conversation_gate.policy import current_web_ingress_policy
from app.credentials.connection_requirements import offers_stand_in
from app.feature_settings import (
    CHAT_PAST_CONVERSATIONS,
    CONVERSATION_MESSAGES,
    child_instructions_allowed,
    effective_setting,
)
from app.guardrails.approval import has_approval_rules
from app.guardrails.policy import resolve as resolve_guardrails
from app.guardrails.tool_risk import ToolRiskPolicy, blocked_names, skills_on
from app.models.agent import Agent
from app.models.conversation import Conversation
from app.models.model import Model
from app.models.organization import Tenant
from app.models.skill import AgentSkillLink
from app.services.authorized_runtime import AuthorizedRuntime, prepare_authorized_runtime
from app.services.company_execution_settings import (
    company_resolved_policy,
    company_runtime_settings,
    skill_mode,
)
from app.services.conversation_agent_context import async_subagent_targets
from app.services.conversation_stream_service import resolve_fallback_chain
from app.team.offers import eligible, may_split, prepared_agents
from app.team.split import TEAM_TASKS
from app.team.tools import tools as team_tools
from app.tool_gateway.catalog import selected_catalog
from app.tool_gateway.search import tool_search
from app.tools.keys import agent_ref

type Way = Literal["ordinary", "lease", "split"]

_KEY = "not-read"
_NEW_CHAT = SimpleNamespace(source="ui", side_chat_parent_id=None)


@dataclass(frozen=True, slots=True)
class RunPreview:
    system: str
    """The instructions without the lines that differ from chat to chat: the person's display
    name, the chat's folder and its skill folder."""
    added: str
    """What the agent's middleware says after them."""
    services: str
    tools: list[dict[str, str]]
    searched: bool
    """The model finds some of its tools with ``tool_search`` instead of in its list."""


@dataclass(frozen=True, slots=True)
class _Child:
    agent: Agent
    model: Model | None
    name: str
    runtime: AuthorizedRuntime


@dataclass(frozen=True, slots=True)
class _Memory:
    profile: str
    writes: bool
    proposes: bool


async def preview_run(
    db: AsyncSession,
    agent: Agent,
    context: OrgContext,
    authz: AuthzService,
    *,
    company: ToolRiskPolicy | None,
    runtime: AuthorizedRuntime,
    saved: bool = True,
    trigger: bool = False,
    excluded: list[dict[str, str]] | None = None,
) -> RunPreview:
    """The run that ``context``'s person would start now: in a new chat, or with ``trigger`` from
    a schedule. ``saved``: the agent is in the database, so it may have memories and workflows."""
    tenant = await db.get_one(Tenant, context.tenant_id)
    contract = (
        not trigger
        and available(context.tenant_id, context.org_id)
        and await enroll_new_chat(db, context)
    )
    cfg = await _config(db, agent, context, tenant, runtime, trigger=trigger)
    children = await _children(db, cfg, authz, trigger=trigger)
    cfg.subagents_config = [
        {
            "name": child.name,
            "description": _subagent_description(child.agent),
            _MOLDY_ACTOR_ID_KEY: str(child.agent.id),
        }
        for child in children
    ]
    if not trigger:
        await _live_chat_settings(db, cfg, saved=saved)
    memory = await _memory(db, cfg, saved=saved, trigger=trigger)
    way = await _way(db, cfg, children, contract=contract, writes=memory.writes, trigger=trigger)
    if trigger and way == "lease" and await _waits_for_approval(db, agent, cfg, company):
        way = "ordinary"
    cfg.tool_risk, cfg.agent_skills = company, skills_on(company, cfg.agent_skills)
    if trigger and way == "ordinary" and company:
        children = [
            child
            for child in children
            if not company.switched_off(agent_ref(child.agent.id, child.agent.name))
        ]
    linked = len(cfg.agent_skills or ())
    if linked and way == "ordinary" and contract and _skills_are_checked(tenant):
        cfg.agent_skills = await _checked_skills(db, cfg)
    withheld = len(cfg.agent_skills or ()) < linked
    reads, run_id = cfg.memory_search_scopes, str(uuid.uuid4())
    stored = cfg.runtime_policy.source == "stored"
    scripts = way == "ordinary" and bool(cfg.agent_skills) and not stored
    configs = _tool_configs(cfg)
    planned_run = planned_tools(
        configs,
        cfg.connection_skipped if way == "ordinary" else [],
        tool_risk=company,
        stored_policy=stored,
        asks=not trigger,
        added=[
            *_memory_tools(cfg, memory, way, run_id, trigger=trigger),
            *await _chat_tools(db, cfg, children, way, run_id, contract=contract, scripts=scripts),
        ],
    )
    model = SimpleNamespace(
        profile={"max_input_tokens": cfg.context_window} if cfg.context_window else None
    )
    services = (
        build_services_prompt(configs, planned_run.tools, tool_risk=company, model=model)
        if settings.tool_manifest_prompt_enabled
        else ""
    )
    memo = shared_memo_access(cfg, proposals=memory.proposes and way == "ordinary")
    system = run_instructions(
        cfg.model_system_prompt,
        thread_id="",
        files=_write_allowed(cfg),
        skills=cfg.agent_skills or (),
        execute=scripts,
        withheld=withheld,
        guides=[TEAM_TASKS] if way == "split" else (),
        reads=reads,
        search=way == "ordinary" and reads is not None,
        saves=write_scopes(cfg.run_path, reads or "both") if memory.writes else None,
        memo=memo or ("read" if way != "ordinary" and _keeps_a_memo_file(cfg) else None),
        profile=memory.profile,
    )
    system = with_services(system, services)
    protected = (
        not trigger and (await current_web_ingress_policy(db, context.tenant_id)).text_only_model
    )
    if protected:
        system = with_rule(system, PLACEHOLDER_GUIDANCE)
    graph = _graph_tools(cfg, way, run_id, trigger=trigger)
    tools, searched = _listed(planned_run, graph, company, model, bool(children), excluded)
    added = _claude_middleware(cfg)
    tools += [
        {"key": f"builtin:{name}", "name": name, "origin": "builtin", "exposure": "direct"}
        for name in _claude_tools(added, protected=protected)
    ]
    says = [text for layer in added if (text := getattr(layer, "system_prompt", None))]
    return RunPreview(system, "\n\n".join(says), services, tools, searched)


async def _config(
    db: AsyncSession,
    agent: Agent,
    context: OrgContext,
    tenant: Tenant,
    runtime: AuthorizedRuntime,
    *,
    trigger: bool,
) -> OrganizationChatConfig:
    """The configuration of the run, without a key: ``_KEY`` stands where one would be. It
    has no tool policy of the company's yet, as a run has none when it chooses its way."""
    model = await db.get(Model, agent.model_id) if agent.model_id else None
    key = None if _allows_keyless_dev_model(model) else _KEY
    identity = resolve_agent_run_identity(
        agent_id=agent.id,
        agent_owner_user_id=agent.user_id,
        runtime_name=agent.runtime_name or make_agent_runtime_name(agent.id),
        identity_mode="fixed" if trigger else agent.identity_mode,
        source=AgentRunSource.TRIGGER if trigger else AgentRunSource.CHAT,
        caller_user_id=None if trigger else context.user_id,
    )
    return OrganizationChatConfig(
        archive_days=0,
        org_context=context,
        provider=model.provider if model else "",
        model_name=model.model_name if model else "",
        api_key=key,
        base_url=None,
        system_prompt=agent.system_prompt,
        tools_config=runtime.tools_config,
        access_plan=runtime.plan,
        thread_id=str(uuid.uuid4()),
        runtime_policy=company_resolved_policy(
            agent.runtime_policy, company_runtime_settings(tenant)
        ),
        model_params=agent.model_params,
        middleware_configs=agent.middleware_configs,
        agent_skills=runtime.agent_skills or None,
        agent_id=str(agent.id),
        context_window=model.context_window if model else None,
        user_id=str(context.user_id),
        model_id=str(model.id) if model else None,
        resolved_model_credential_id=key,
        model_fallback_chain=await resolve_fallback_chain(db, agent.model_fallback_list),
        agent_owner_user_id=str(agent.user_id),
        caller_user_id=str(identity.caller_user_id) if identity.caller_user_id else None,
        credential_subject_user_id=str(identity.credential_subject_user_id),
        identity_mode=identity.identity_mode,
        agent_runtime_name=identity.runtime_name,
        guardrail_rules=await resolve_guardrails(
            db, context.tenant_id, agent.id, agent.runtime_profile
        ),
        guardrail_resolved=True,
        run_path="trigger" if trigger else "chat",
        unattended_approval="wait" if trigger else None,
    )


async def _children(
    db: AsyncSession, cfg: OrganizationChatConfig, authz: AuthzService, *, trigger: bool
) -> list[_Child]:
    """The linked agents the run may hand work to, each with what it would bring."""
    plan, found = cfg.access_plan, []
    if plan is None:
        return []
    parent = resolve_agent_run_identity(
        agent_id=uuid.UUID(cfg.agent_id or ""),
        agent_owner_user_id=uuid.UUID(cfg.agent_owner_user_id or ""),
        runtime_name=cfg.agent_runtime_name or "",
        identity_mode=cfg.identity_mode or "fixed",
        source=AgentRunSource.TRIGGER if trigger else AgentRunSource.CHAT,
        caller_user_id=None if trigger else cfg.org_context.user_id,
    )
    for link in plan.sub_agent_links:
        child = link.sub_agent
        if child is None:
            continue
        identity = derive_child_agent_run_identity(parent, child)
        runtime = await prepare_authorized_runtime(
            child,
            path="subagent",
            context=cfg.org_context,
            db=db,
            identity=identity,
            authz=authz,
            root=False,
            parent_required=child_link_required(plan, link),
            preview=True,
        )
        model = await db.get(Model, child.model_id) if child.model_id else None
        found.append(_Child(child, model, identity.runtime_name, runtime))
    return found


def _skills_are_checked(tenant: Tenant) -> bool:
    chat = SimpleNamespace(**vars(_NEW_CHAT), tenant_id=tenant.id, created_at=datetime.now(UTC))
    return skill_mode(tenant, cast(Conversation, chat)) == "enforce"


async def _checked_skills(db: AsyncSession, cfg: OrganizationChatConfig) -> list[dict[str, Any]]:
    """The skills whose installation and inspection hold. One that the draft adds has no link
    to check yet, so it stays when it was inspected."""
    from app.marketplace.skill_execution_profiles import SkillReader, checked_mounts

    linked = {
        str(skill_id)
        for skill_id in await db.scalars(
            select(AgentSkillLink.skill_id).where(
                AgentSkillLink.agent_id == uuid.UUID(cfg.agent_id or "")
            )
        )
    }
    skills = cfg.agent_skills or []
    attached = [skill for skill in skills if str(skill["id"]) in linked]
    kept = {
        str(skill["id"]): skill
        for skill in await checked_mounts(
            replace(cfg, agent_skills=attached), SkillReader(cfg.org_context), db
        )
    }
    return [
        kept.get(str(skill["id"]), skill)
        for skill in skills
        if str(skill["id"]) in kept or (str(skill["id"]) not in linked and skill.get("inspection"))
    ]


async def _live_chat_settings(
    db: AsyncSession, cfg: OrganizationChatConfig, *, saved: bool
) -> None:
    """What ``resolve_agent_context`` turns on for a chat made on the chat screen."""
    from app.workflows.chat_tool import specs_for_agent

    context, policy = cfg.org_context, cfg.runtime_policy.effective
    if saved:
        cfg.workflow_tools = await specs_for_agent(db, context, uuid.UUID(cfg.agent_id or ""))
    cfg.past_conversations = (
        policy.past_conversations
        and (await effective_setting(db, CHAT_PAST_CONVERSATIONS, context)).value is True
    )
    cfg.conversation_messages = (
        policy.conversation_messages
        and settings.inbox_agent_sources_enabled
        and (await effective_setting(db, CONVERSATION_MESSAGES, context)).value is True
    )
    cfg.async_subagents = await async_subagent_targets(
        db, cast(Conversation, _NEW_CHAT), context, policy, cfg.subagents_config or []
    )


async def _memory(
    db: AsyncSession, cfg: OrganizationChatConfig, *, saved: bool, trigger: bool
) -> _Memory:
    """What the run reads of the person's own memories and may save. An agent that is not saved
    yet has none of its own, and the person's settings decide alone."""
    reader = cfg if saved else replace(cfg, agent_id=None)
    profile, _ = await load_memory_context_in(reader, db)
    cfg.memory_search_scopes, cfg.shared_memo = reader.memory_search_scopes, reader.shared_memo
    writes = await memory_write_policy_in(reader, db, is_trigger_mode=trigger) != "off"
    shared = cfg.agent_owner_user_id != cfg.user_id
    proposes = writes and (shared or not memo_governed()) and await memo_proposals_enabled(cfg, db)
    return _Memory(profile, writes, proposes)


def _tool_configs(cfg: OrganizationChatConfig) -> list[dict[str, Any]]:
    """The agent's own tools and those its skills bring (none when the run itself would refuse
    them)."""
    try:
        return build_skill_dependency_tool_configs(
            agent_skills=cfg.agent_skills or [],
            existing_tool_configs=cfg.tools_config,
            user_id=str(cfg.org_context.user_id),
            agent_id=cfg.agent_id,
            org_id=str(cfg.org_context.org_id),
            tenant_id=str(cfg.org_context.tenant_id),
        )
    except ValueError:
        return []


async def _way(
    db: AsyncSession,
    cfg: OrganizationChatConfig,
    children: Sequence[_Child],
    *,
    contract: bool,
    writes: bool,
    trigger: bool,
) -> Way:
    if not settings.prepared_run_lease_enabled:
        return "ordinary"
    stands_in = offers_stand_in(cfg.connection_skipped)
    if (
        contract
        and may_split(cfg)
        and not stands_in
        and not any(
            child.runtime.tools_config or child.agent.middleware_configs for child in children
        )
        and await child_instructions_allowed(db, cfg.org_context)
        and await prepared_agents(db, cfg, [child.agent.id for child in children])
        and not (writes and await memo_proposals_enabled(cfg, db))
        and _fits_a_lease(cfg, children, writes=writes, team=True)
    ):
        return "split"
    if not trigger and (
        has_live_chat_tools(cfg, split=False)
        or (settings.chat_run_recovery_enabled and await _recovers(db, cfg, children, version=1))
        or (contract and needs_execution_receipt(cfg))
    ):
        return "ordinary"
    return "lease" if _fits_a_lease(cfg, children, writes=writes, team=False) else "ordinary"


async def _recovers(
    db: AsyncSession, cfg: OrganizationChatConfig, children: Sequence[_Child], *, version: int
) -> bool:
    """Whether a lost worker's run could go on from its checkpoint. A run pins the version of
    each skill that was inspected, which a preview does not: any pin stands for it."""
    plan = cfg.access_plan
    alone = replace(
        cfg,
        subagents_config=None,
        async_subagents=(),
        access_plan=plan and replace(plan, sub_agent_links=()),
        agent_skills=_pinned(cfg.agent_skills),
    )
    if recovery_runtime_digest(alone, version=version) is None:
        return False
    return not children or (
        all(child_runtime_pin(_child_config(cfg, child), {"tools": []}) for child in children)
        and await child_instructions_allowed(db, cfg.org_context)
    )


def _pinned(skills: list[dict[str, Any]] | None) -> list[dict[str, Any]]:
    return [
        skill | DefinitionPin("skill", uuid.UUID(skill["id"]), "0" * 64, False).fields()
        for skill in skills or []
    ]


def _child_config(cfg: OrganizationChatConfig, child: _Child) -> OrganizationChatConfig:
    """The part of a linked agent's configuration that decides what its parent may do with it."""
    key = None if _allows_keyless_dev_model(child.model) else _KEY
    return replace(
        cfg,
        agent_id=str(child.agent.id),
        user_id=str(child.agent.user_id),
        api_key=key,
        resolved_model_credential_id=key,
        model_id=str(child.model.id) if child.model else None,
        tools_config=child.runtime.tools_config,
        access_plan=child.runtime.plan,
        agent_skills=_pinned(child.runtime.agent_skills),
        subagents_config=None,
        async_subagents=(),
        model_fallback_chain=None,
        workflow_tools=[],
    )


def _fits_a_lease(
    cfg: OrganizationChatConfig,
    children: Sequence[_Child],
    *,
    writes: bool,
    team: bool,
) -> bool:
    """Whether frozen inputs can hold the run (``PreparedRunResolver``)."""
    if has_approval_rules(cfg.guardrail_rules):
        return False
    try:
        require_lease_supported(
            cfg,
            builtin_types=DEEPAGENT_BUILTIN_TYPES,
            provider_middleware=get_provider_middleware(cfg.provider),
            memory_write_policy="auto" if writes else "off",
            team_memory=team and writes,
        )
        _require_lease_model(cfg.provider, cfg.model_name, cfg.model_params)
        for child in children:
            if (
                child.model is None
                or child.runtime.agent_skills
                or any(config.get("mcp_server_url") for config in child.runtime.tools_config)
                or configured_middleware_types(
                    child.agent.middleware_configs, DEEPAGENT_BUILTIN_TYPES
                )
                or get_provider_middleware(child.model.provider)
            ):
                return False
            _require_lease_model(
                child.model.provider, child.model.model_name, child.agent.model_params
            )
    except PreparedRunUnsupportedError:
        return False
    return True


def _require_lease_model(provider: str, name: str, params: dict[str, Any] | None) -> None:
    lease_model_spec(
        provider=provider,
        model_name=name,
        api_key=_KEY,
        base_url=None,
        model_params=params,
        context_window=None,
    )


async def _waits_for_approval(
    db: AsyncSession, agent: Agent, cfg: OrganizationChatConfig, company: ToolRiskPolicy | None
) -> bool:
    """Whether a schedule has a call that waits for approval, and so does not run in a lease."""
    from app.services.chat.trigger_blocked_tools import trigger_blocked_tools_for_agent_tree

    if await trigger_blocked_tools_for_agent_tree(
        agent, db=db, context=cfg.org_context, plan=cfg.access_plan, read_only=True
    ):
        return True
    sources = PreparedRunSources(
        cfg=replace(cfg, tool_risk=company),
        model=cast(LeaseModelSpec, None),
        messages_history=(),
        data_dir=runtime_data_dir(),
        run_root=Path(),
        is_trigger_mode=True,
    )
    tools = prepared_tool_set(
        _tool_configs(cfg),
        create_tool=create_tool_for_runtime,
        allow_mcp=True,
        stored_policy=cfg.runtime_policy.source == "stored",
    )
    try:
        _refuse_unattended_approvals(sources, _runtime_preparation_bindings(), tools, [])
    except PreparedRunUnsupportedError:
        return True
    return False


def _keeps_a_memo_file(cfg: OrganizationChatConfig) -> bool:
    file = runtime_data_dir() / "agents" / str(cfg.agent_id) / "AGENTS.md"
    return not memo_governed() and file.is_file()


def _memory_tools(
    cfg: OrganizationChatConfig, memory: _Memory, way: Way, run_id: str, *, trigger: bool
) -> list[BaseTool]:
    found: list[BaseTool] = []
    if memory.writes:
        found += build_memory_tools(
            context=cfg.org_context,
            agent_id=cfg.agent_id,
            conversation_id=cfg.thread_id,
            is_trigger_mode=trigger,
            agent_memo_proposals=memory.proposes and way == "ordinary",
            run_path=cfg.run_path,
        )
    if way == "ordinary" and cfg.memory_search_scopes is not None:
        found.append(
            build_memory_search_tool(
                context=cfg.org_context,
                agent_id=cfg.agent_id,
                scopes=cfg.memory_search_scopes,
                run_id=run_id,
            )
        )
    return found


async def _chat_tools(
    db: AsyncSession,
    cfg: OrganizationChatConfig,
    children: Sequence[_Child],
    way: Way,
    run_id: str,
    *,
    contract: bool,
    scripts: bool,
) -> list[BaseTool]:
    """The tools a run gets from its skills, and a chat from its settings and linked agents."""
    from app.async_tasks.tools import async_task_tools_for_run
    from app.conversation_messages.tools import send_tools_for_run
    from app.conversation_reference.tools import reference_tools_for_run
    from app.workflows.chat_tool import workflow_tools_for_run

    found: list[BaseTool] = []
    if scripts:
        found += await _skill_tools(db, cfg, run_id)
    if cfg.run_path != "chat" or way == "lease":
        return found
    found += workflow_tools_for_run(cfg, run_id)
    found += reference_tools_for_run(cfg)
    found += async_task_tools_for_run(cfg, run_id)
    found += send_tools_for_run(cfg, run_id)
    if way == "split" or (contract and await _offers_team_tools(db, cfg, children)):
        found += team_tools(child=False, split=way == "split")
    return found


async def _offers_team_tools(
    db: AsyncSession, cfg: OrganizationChatConfig, children: Sequence[_Child]
) -> bool:
    """Whether an ordinary run talks with the linked agents it has given work to."""
    if not children or not await _recovers(db, cfg, children, version=2):
        return False
    if cfg.async_subagents:
        return bool(await prepared_agents(db, cfg, [child.agent.id for child in children]))
    return any([await eligible(db, cfg, _child_config(cfg, child)) for child in children])


async def _skill_tools(
    db: AsyncSession, cfg: OrganizationChatConfig, run_id: str
) -> list[BaseTool]:
    from app.agent_runtime.skill_executor import _create_skill_execute_tool
    from app.marketplace.skill_execution_profiles import SkillReader
    from app.marketplace.skill_runtime import SkillToolContext
    from app.skills.execution.skill_images import batch_tool, provider_available

    unused = SkillToolContext(
        cfg.thread_id, Path(), Path(), run_id=run_id, tenant_id=cfg.org_context.tenant_id
    )
    found = [_create_skill_execute_tool(unused)]
    if (
        settings.skill_image_consent
        and any(
            skill.get("slug") == "image-generation" and skill.get("_execution_adapter") == "image"
            for skill in cfg.agent_skills or []
        )
        and await provider_available(
            db, SkillReader(cfg.org_context), uuid.UUID(cfg.agent_id or "")
        )
    ):
        found.append(batch_tool(unused))
    return found


def _graph_tools(cfg: OrganizationChatConfig, way: Way, run_id: str, *, trigger: bool) -> list[str]:
    """The tools that Deep Agents and the run's middleware give the model."""
    if way != "ordinary":
        names = [tool.name for tool in FilesystemMiddleware().tools]
        return [*(name for name in names if name != "execute"), "task"]
    stored = cfg.runtime_policy.source == "stored"
    files = (
        _stored_filesystem_tool_names(cfg.runtime_policy)
        if stored
        else _MOLDY_FILESYSTEM_TOOL_NAMES
    )
    names = [*(name for name in files if name != "execute"), "task"]
    if not stored or cfg.runtime_policy.effective.todo.enabled:
        names.append("write_todos")
    return names if trigger else [*names, *_document_tools(cfg, run_id)]


def _claude_middleware(cfg: OrganizationChatConfig) -> list[Any]:
    """The middleware of the agent that gives the model tools and words of its own. It is made
    as a run makes it, which reaches and saves nothing; the other kinds are not made here."""
    return build_middleware_instances(
        [
            config
            for config in cfg.middleware_configs or ()
            if (kind := str(config.get("type"))) not in DEEPAGENT_BUILTIN_TYPES
            and MIDDLEWARE_REGISTRY.get(kind, {}).get("provider_specific") == "anthropic"
        ]
    )


def _claude_tools(middleware: Sequence[Any], *, protected: bool) -> list[str]:
    """The names of their tools. A chat whose personal data is ``protected`` leaves out those
    that are sent as a type of Claude's own (``conversation_gate/model_middleware.py``)."""
    return [
        tool.name
        for layer in middleware
        if not (protected and hasattr(layer, "tool_type"))
        for tool in layer.tools
    ]


def _document_tools(cfg: OrganizationChatConfig, run_id: str) -> list[str]:
    from app.agent_runtime.attachment_contract import AttachmentInputs
    from app.agent_runtime.document_tools import DocumentTools
    from app.agent_runtime.saved_documents import tools_for

    reading = (
        DocumentTools(AttachmentInputs({}, None)).tools() if settings.document_range_tools else []
    )
    layers, _ = tools_for(cfg, run_id, False, None)
    return [tool.name for tool in [*reading, *(tool for layer in layers for tool in layer.tools)]]


def _listed(
    planned: PlannedTools,
    graph: Sequence[str],
    company: ToolRiskPolicy | None,
    model: Any,
    delegates: bool,
    excluded: list[dict[str, str]] | None,
) -> tuple[list[dict[str, str]], bool]:
    """The model's tool list. A tool the company blocks is ``excluded`` from it, and one the
    model has to search for is not in it."""
    from app.agent_runtime.mcp_tool_loader import connection_requirement

    def row(name: str, origin: str = "platform", exposure: str = "direct") -> dict[str, str]:
        key = f"builtin:{name}" if origin in {"platform", "builtin", "delegation"} else name
        return {"key": key, "name": name, "origin": origin, "exposure": exposure}

    blocked = blocked_names(company, planned.tools) if company else frozenset()
    kept = [tool for tool in planned.tools if tool.name not in blocked]
    catalog = selected_catalog(model, kept)
    hidden = catalog.unpinned if catalog else frozenset()
    if excluded is not None:
        names = [*graph, *(tool.name for tool in planned.tools)]
        excluded.extend({"reason": "policy"} for name in names if name in blocked)
    rows = [
        row(name, "delegation", "estimated") if name == "task" and delegates else row(name)
        for name in graph
        if name not in blocked
    ]
    rows += [
        row(
            tool.name,
            planned.origins.get(tool.name, "platform"),
            "connect" if connection_requirement(tool) is not None else "direct",
        )
        for tool in kept
        if tool.name not in hidden
    ]
    if catalog:
        steps = tool_search(catalog)
        rows += [row(tool.name) for step in steps for tool in getattr(step, "tools", ())]
    return rows, catalog is not None


__all__ = ["RunPreview", "preview_run"]
