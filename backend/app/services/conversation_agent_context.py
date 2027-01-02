"""Conversation AgentConfig resolution extracted from ``conversation_stream_service``."""

from __future__ import annotations

import uuid
from typing import Any, Literal

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.agent_runtime.credential_access import AgentCredentialAccess
from app.agent_runtime.credential_resolution import (
    resolved_llm_credential_id,
    resolved_llm_credential_scope,
    resolved_llm_credential_version,
)
from app.agent_runtime.fallback_credentials import bind_fallback_credentials
from app.agent_runtime.identity import (
    AgentRunIdentity,
    AgentRunSource,
    make_agent_runtime_name,
    resolve_agent_run_identity,
)
from app.agent_runtime.memory_paths import RunPath
from app.agent_runtime.run_secrets import collect_cfg_secret_values
from app.agent_runtime.runtime_config import (
    AgentConfig,
    AsyncSubagentTarget,
    OrganizationChatConfig,
)
from app.agent_runtime.runtime_policy import (
    SKILL_BUILDER_RUNTIME_POLICY,
    ResolvedRuntimePolicy,
    RuntimePolicySnapshotError,
    RuntimePolicyV1,
)
from app.agent_runtime.subagents import build_subagents_config
from app.async_tasks.targets import prepared_target_ids
from app.authz.conversation_scope import require_private_conversation
from app.authz.independent_job_authority import supports_independent_chat_memory
from app.authz.org_context import OrgContext
from app.authz.room_execution_context import RoomExecutionContext
from app.config import settings
from app.conversation_gate.decisions import GateReason, GateRejected
from app.conversation_gate.policy import GatePolicy
from app.conversation_gate.room_instructions import (
    earlier_instructions,
    question_dates,
    read_run_instructions,
)
from app.credentials.run_resolution import connections_collected
from app.dependencies import CurrentUser
from app.error_codes import agent_not_found, conversation_not_found
from app.exceptions import ConflictError
from app.feature_settings import (
    AGENTS_ASYNC_SUBAGENTS,
    CHAT_PAST_CONVERSATIONS,
    CHAT_STEER,
    CONVERSATION_MESSAGES,
    effective_setting,
)
from app.llm_gateway.capabilities import catalog_details
from app.llm_gateway.system_chat import role_route
from app.models.agent import (
    AGENT_RUNTIME_PROFILE_ASSISTANT_EDIT,
    AGENT_RUNTIME_PROFILE_BUILDER,
    AGENT_RUNTIME_PROFILE_SKILL_BUILDER,
    AGENT_RUNTIME_PROFILE_STANDARD,
    AGENT_RUNTIME_PROFILE_WORKFLOW_EDIT,
    Agent,
)
from app.models.conversation import (
    AGENT_BUILDER_SOURCE,
    ASSISTANT_EDIT_SOURCE,
    INDEPENDENT_JOB_SOURCE,
    PRIVATE_CHAT_SOURCES,
    WORKFLOW_EDIT_SOURCE,
    Conversation,
)
from app.models.credential import Credential
from app.models.model import Model
from app.models.organization import Organization
from app.schemas.retention import org_retention
from app.services import chat_service
from app.services.authorized_runtime import prepare_authorized_runtime
from app.services.conversation_run_steers import CONVERSATION_STEERS
from app.services.conversation_runtime_policy import snapshot_from_conversation
from app.services.conversation_stream_protocol import stream_attr
from app.services.runtime_links import runnable_agent


async def load_execution_conversation(
    db: AsyncSession, conversation_id: uuid.UUID, context: OrgContext
) -> Conversation:
    """Load the runtime tree only after authorizing this conversation's own entry point."""
    await require_private_conversation(db, conversation_id, context)
    conv = await chat_service.get_owned_conversation_with_agent(db, conversation_id, context)
    if not conv or (conv.user_id, conv.org_id, conv.tenant_id) != (
        context.user_id,
        context.org_id,
        context.tenant_id,
    ):
        raise conversation_not_found()
    return conv


async def _routed_model(
    db: AsyncSession,
    model_id: uuid.UUID,
    agent: Agent,
    context: OrgContext,
    identity: AgentRunIdentity,
) -> tuple[Model, dict[str, Any]] | None:
    """The run's chosen model and its key, or ``None`` when either is no longer available."""
    from app.services.run_model_routing import usable_model

    model = await usable_model(db, model_id, tenant_id=context.tenant_id, org_id=context.org_id)
    if model is None:
        return None
    entry = {
        "provider": model.provider,
        "model_name": model.model_name,
        "base_url": model.base_url,
        "model_id": str(model.id),
    }
    bound = await bind_fallback_credentials(
        db,
        [entry],
        agent,
        AgentCredentialAccess(context, identity),
        record_credential_ids=True,
        selected_as_primary=True,
    )
    route, *alternatives = bound or [{"api_key": None}]
    if alternatives:
        route["alternatives"] = alternatives
    if route.get("api_key") is not None:
        key = await db.get_one(Credential, uuid.UUID(route["resolved_credential_id"]))
        route["credential_scope"] = "tenant" if key.scope == "tenant" else "personal"
    return None if "api_key" in route and route["api_key"] is None else (model, route)


def _started_by(
    context: OrgContext, run_path: RunPath, user: CurrentUser
) -> tuple[AgentRunSource, uuid.UUID | None]:
    """Where the run started and who called it. The owner's approval resumes a schedule or an
    Agent API run without becoming its caller. A start that cannot be found has no caller."""
    if isinstance(context, RoomExecutionContext):
        return context.root_source, context.human_caller
    if run_path == "trigger":
        return AgentRunSource.TRIGGER, None
    if run_path == "workflow":
        return AgentRunSource.WORKFLOW, user.id
    if run_path == "chat":
        return AgentRunSource.CHAT, user.id
    return AgentRunSource.CHANNEL, None


async def resolve_agent_context(
    db: AsyncSession,
    conversation_id: uuid.UUID,
    user: CurrentUser,
    *,
    context: OrgContext,
    checkpoint_id: str | None = None,
    include_subagents: bool = True,
    contract_chat: bool | None = None,
    room_text_policy: GatePolicy | None = None,
    connection_mode: Literal["raise", "collect"] = "raise",
    routed_model_id: uuid.UUID | None = None,
    run_path: RunPath = "chat",
) -> AgentConfig:
    """conversation + agent -> AgentConfig; ``include_subagents=False`` skips legacy children.

    ``run_path`` is where a resumed run first started: its identity and its children are
    built as they were then. A room run stays ``chat``.

    ``connection_mode="collect"`` (2-2): a required tool whose connection the start can
    wait for is left out of the configuration and its requirement kept in
    ``cfg.connection_requirements`` instead of failing the start.
    """

    room = isinstance(context, RoomExecutionContext)
    if room_text_policy is not None and (
        not room
        or room_text_policy.surface != "room_text"
        or room_text_policy.tenant_id != context.tenant_id
    ):
        raise GateRejected(GateReason.INVALID_ADMISSION)
    if room and user.id != context.user_id:
        raise conversation_not_found()
    conv = await load_execution_conversation(db, conversation_id, context)

    agent = conv.agent
    if agent is None or (room and agent.runtime_profile != AGENT_RUNTIME_PROFILE_STANDARD):
        raise agent_not_found()

    agent = await runnable_agent(db, agent, context)

    try:
        runtime_policy = snapshot_from_conversation(conv)
    except RuntimePolicySnapshotError as exc:
        raise ConflictError(exc.code, exc.code) from None
    if runtime_policy is None:
        raise ConflictError(
            "RUNTIME_POLICY_SNAPSHOT_INVALID",
            "RUNTIME_POLICY_SNAPSHOT_INVALID",
        )

    if (
        conv.source == AGENT_BUILDER_SOURCE
        or agent.runtime_profile == AGENT_RUNTIME_PROFILE_BUILDER
    ):
        from app.services.builder_conversation import resolve_builder_graph_config

        if user.id != context.user_id:
            raise conversation_not_found()
        return await resolve_builder_graph_config(
            db, conv, agent, context, runtime_policy, checkpoint_id=checkpoint_id
        )

    if (
        conv.source == ASSISTANT_EDIT_SOURCE
        or agent.runtime_profile == AGENT_RUNTIME_PROFILE_ASSISTANT_EDIT
    ):
        from app.services.assistant_conversation import resolve_assistant_graph_config

        if user.id != context.user_id:
            raise conversation_not_found()
        return await resolve_assistant_graph_config(
            db, conv, agent, context, runtime_policy, checkpoint_id=checkpoint_id
        )

    if agent.runtime_profile == AGENT_RUNTIME_PROFILE_SKILL_BUILDER:
        if conv.source == INDEPENDENT_JOB_SOURCE:
            raise ConflictError(
                "independent_job_unsupported", "독립 작업에 지원되지 않는 에이전트입니다"
            )
        return await _resolve_skill_builder_agent_context(
            db,
            conv,
            agent,
            user,
            runtime_policy=SKILL_BUILDER_RUNTIME_POLICY,
            context=context,
            checkpoint_id=checkpoint_id,
        )

    if (
        conv.source == WORKFLOW_EDIT_SOURCE
        or agent.runtime_profile == AGENT_RUNTIME_PROFILE_WORKFLOW_EDIT
    ):
        from app.services.workflow_editor_conversation import resolve_workflow_editor

        if user.id != context.user_id:
            raise conversation_not_found()
        return await resolve_workflow_editor(
            db, conv, agent, context, runtime_policy, checkpoint_id=checkpoint_id
        )

    if agent.model is None:
        from fastapi import HTTPException

        raise HTTPException(
            status_code=422,
            detail=(
                "agent has no model bound — open agent settings and pick a model before chatting."
            ),
        )

    source, caller = _started_by(context, run_path, user)
    identity = resolve_agent_run_identity(
        agent_id=agent.id,
        agent_owner_user_id=agent.user_id,
        runtime_name=agent.runtime_name or make_agent_runtime_name(agent.id),
        identity_mode=agent.identity_mode,
        source=source,
        caller_user_id=caller,
    )

    from app.llm_gateway.registry import apply_bindings, resolve_chat_key

    api_key, registered = await resolve_chat_key(
        db,
        agent,
        AgentCredentialAccess(context, identity),
        stream_attr("resolve_llm_api_key_for_agent"),
    )
    llm_credential_scope = resolved_llm_credential_scope()
    used_credential_id = resolved_llm_credential_id()
    from app.authz.execution_mode import available, enroll_new_chat

    if contract_chat is None:
        contract_chat = (
            not room
            and conv.source == "ui"
            and available(context.tenant_id, context.org_id)
            and await enroll_new_chat(db, context)
        )
    pin_model = room or contract_chat
    used_credential_version = resolved_llm_credential_version() if pin_model else None
    model = agent.model
    selected_route: dict[str, Any] | None = None
    if routed_model_id is not None and not room:
        routed = await _routed_model(db, routed_model_id, agent, context, identity)
        if routed is not None:
            model, route = routed
            selected_route = route
            registered = []
            if route.get("api_key") is not None:
                api_key = route["api_key"]
                used_credential_id = route["resolved_credential_id"]
                llm_credential_scope = route["credential_scope"]
                used_credential_version = (
                    route["resolved_credential_version"] if pin_model else None
                )
    base_url = selected_route.get("base_url") if selected_route else model.base_url

    collected: list[dict[str, Any]] | None = [] if connection_mode == "collect" else None
    with connections_collected(collected):
        runtime = await prepare_authorized_runtime(
            agent,
            path="chat",
            context=context,
            db=db,
            identity=identity,
            conversation_id=str(conversation_id),
            model_only=room_text_policy is not None,
        )

    fallback_chain = await stream_attr("resolve_fallback_chain")(db, agent.model_fallback_list)
    fallback_chain = await bind_fallback_credentials(
        db,
        fallback_chain,
        agent,
        AgentCredentialAccess(context, identity),
        record_credential_ids=True,
    )
    provider_api_keys: dict[str, str | None] | None = (
        {model.provider: api_key} if api_key is not None else None
    )

    effective_prompt = chat_service.build_effective_prompt(agent)
    profile = ""
    if not room and source is AgentRunSource.CHAT:
        profile = stream_attr("with_user_display_name_context")("", user)

    steerable = not room and (
        settings.inbox_agent_sources_enabled
        or (
            conv.source != INDEPENDENT_JOB_SOURCE
            and (await effective_setting(db, CHAT_STEER, context)).value is True
        )
    )
    archive_days = 0
    if not room:
        archive_days = org_retention(
            await db.scalar(
                select(Organization.settings).where(
                    Organization.id == context.org_id, Organization.tenant_id == context.tenant_id
                )
            )
        ).archive_days
    cfg = OrganizationChatConfig(
        archive_days=archive_days,
        main_output_limit=(
            model.max_output_tokens
            if agent.is_moldy_managed and not room and model.provider == "openai_compatible"
            else None
        ),
        org_context=context,
        provider=model.provider,
        independent_job=conv.source == INDEPENDENT_JOB_SOURCE,
        memory_writes_allowed=not room and conv.source not in PRIVATE_CHAT_SOURCES,
        model_name=model.model_name,
        api_key=api_key,
        base_url=base_url,
        system_prompt=effective_prompt,
        user_profile_context=profile,
        room_dates=await question_dates(db, context) if room else (),
        room_instructions=await read_run_instructions(db, context) if room else None,
        room_instructions_placed=await earlier_instructions(db, context) if room else (),
        tools_config=runtime.tools_config,
        conversation_gate=room_text_policy,
        access_plan=runtime.plan,
        thread_id=str(conversation_id),
        runtime_policy=runtime_policy,
        model_params=(agent.model_params if model.provider == agent.model.provider else None),
        middleware_configs=agent.middleware_configs,
        agent_skills=runtime.agent_skills or None,
        agent_id=str(agent.id),
        agent_name=agent.name,
        provider_api_keys=provider_api_keys,
        cost_per_input_token=(
            float(model.cost_per_input_token) if model.cost_per_input_token else None
        ),
        cost_per_output_token=(
            float(model.cost_per_output_token) if model.cost_per_output_token else None
        ),
        context_window=model.context_window,
        user_id=str(user.id),
        model_id=str(model.id) if model else None,
        model_catalog=catalog_details(model),
        llm_credential_id=(
            str(agent.llm_credential.id)
            if agent.llm_credential is not None and model is agent.model
            else None
        ),
        llm_credential_scope=llm_credential_scope,
        resolved_model_credential_id=used_credential_id,
        resolved_model_credential_version=used_credential_version,
        model_default_credential_id=(
            str(model.default_credential_id) if room and model.default_credential_id else None
        ),
        model_fallback_chain=fallback_chain,
        checkpoint_id=checkpoint_id,
        agent_owner_user_id=str(agent.user_id),
        caller_user_id=str(identity.caller_user_id) if identity.caller_user_id else None,
        archive_owner_user_id=str(conv.user_id),
        steer_store=CONVERSATION_STEERS if steerable else None,
        credential_subject_user_id=str(identity.credential_subject_user_id),
        identity_mode=identity.identity_mode,
        agent_runtime_name=identity.runtime_name,
    )
    apply_bindings(cfg, registered)
    if selected_route:
        cfg.model_catalog = selected_route.get("catalog") or cfg.model_catalog
        cfg.model_fallback_chain = (
            selected_route.get("alternatives", []) + (cfg.model_fallback_chain or [])
        ) or None
    from app.workflows.chat_tool import specs_for_agent

    if not room:
        cfg.workflow_tools = await specs_for_agent(db, context, agent.id)
        cfg.run_path = run_path
    if run_path == "trigger":
        from app.agent_runtime.schedule_stop import waiting_stop

        cfg.schedule_stop = await waiting_stop(db, conversation_id)
    cfg.past_conversations = (
        conv.source == "ui"
        and runtime_policy.effective.past_conversations
        and (await effective_setting(db, CHAT_PAST_CONVERSATIONS, context)).value is True
    )
    cfg.conversation_messages = (
        conv.source == "ui"
        and runtime_policy.effective.conversation_messages
        and settings.inbox_agent_sources_enabled
        and (await effective_setting(db, CONVERSATION_MESSAGES, context)).value is True
    )
    from app.approvals.tool_grants import live as live_tool_grants

    if not room:
        cfg.tool_grants = await live_tool_grants(db, conversation_id)
    if include_subagents and not cfg.independent_job and not cfg.room_text_only:
        with connections_collected(collected):
            cfg.subagents_config, cfg.subagent_display_names = await build_subagents_config(
                agent,
                db=db,
                parent_cfg=cfg,
                is_trigger_mode=False,
                contract_chat=contract_chat,
            )
        cfg.async_subagents = await async_subagent_targets(
            db, conv, context, runtime_policy.effective, cfg.subagents_config
        )
    cfg.connection_requirements = collected or []
    cfg.secret_values.update(collect_cfg_secret_values(cfg))
    return cfg


async def _resolve_skill_builder_agent_context(
    db: AsyncSession,
    conv: Any,
    agent: Any,
    user: CurrentUser,
    *,
    context: OrgContext,
    runtime_policy: ResolvedRuntimePolicy,
    checkpoint_id: str | None,
) -> AgentConfig:
    """히든 빌더 에이전트의 대화 → AgentConfig (스펙 AD-1/AD-3/AD-5).

    모델은 seed 시점 FK가 아니라 **항상** System LLM(text_primary)로 재해석하고
    (ADR-019), 빌더 세션을 conversation_id 역참조로 찾아 드래프트 워크스페이스
    경로와 ``moldy.skill_draft`` stream-head 페이로드를 cfg에 싣는다.
    """

    from app.error_codes import system_llm_not_configured
    from app.services import skill_draft_workspace
    from app.services.skill_builder_run_access import load_skill_builder_run_session
    from app.services.system_credential_resolver import (
        SystemModelNotConfiguredError,
        resolve_system_model,
    )

    if user.id != context.user_id:
        raise conversation_not_found()
    await require_private_conversation(db, conv.id, context)

    session = await load_skill_builder_run_session(db, conv.id, context)
    if session is None:
        raise conversation_not_found()

    if session.draft_workspace_path is not None and (
        session.draft_workspace_path != skill_draft_workspace.workspace_storage_path(session.id)
    ):
        raise conversation_not_found()

    try:
        resolved = await resolve_system_model(db, "text_primary", tenant_id=context.tenant_id)
    except SystemModelNotConfiguredError as exc:
        raise system_llm_not_configured() from exc

    if not session.draft_workspace_path:
        session.draft_workspace_path = skill_draft_workspace.create_workspace(session.id)
        await db.flush()

    from app.agent_runtime.skill_builder.tools import SESSION_CONSENT_ELIGIBLE_TOOLS

    consented_tools: list[str] = []
    consent_offer_tools: list[str] = []
    if not skill_draft_workspace.draft_requires_network(session.draft_workspace_path):
        consented_tools = sorted(
            name for name in (session.tool_consents or {}) if name in SESSION_CONSENT_ELIGIBLE_TOOLS
        )
        consent_offer_tools = sorted(SESSION_CONSENT_ELIGIBLE_TOOLS - set(consented_tools))

    identity = resolve_agent_run_identity(
        agent_id=agent.id,
        agent_owner_user_id=agent.user_id,
        runtime_name=agent.runtime_name or make_agent_runtime_name(agent.id),
        identity_mode=agent.identity_mode,
        source=AgentRunSource.CHAT,
        caller_user_id=user.id,
    )

    cfg = AgentConfig(
        org_context=context,
        provider=resolved.provider,
        model_name=resolved.model_name,
        api_key=resolved.api_key,
        base_url=resolved.base_url,
        system_model_route=await role_route(db, context.tenant_id, resolved, "skill_builder"),
        system_prompt=agent.system_prompt,
        tools_config=[],
        thread_id=str(conv.id),
        runtime_policy=runtime_policy,
        agent_id=str(agent.id),
        agent_name=agent.name,
        user_id=str(user.id),
        model_id=str(agent.model_id) if agent.model_id else None,
        checkpoint_id=checkpoint_id,
        agent_owner_user_id=str(agent.user_id),
        caller_user_id=str(user.id),
        credential_subject_user_id=str(identity.credential_subject_user_id),
        identity_mode=identity.identity_mode,
        agent_runtime_name=identity.runtime_name,
        runtime_profile="skill_builder",
        skill_builder_session_id=str(session.id),
        draft_workspace_path=session.draft_workspace_path,
        skill_draft_brief=skill_draft_workspace.build_skill_draft_brief(session),
        skill_builder_consented_tools=consented_tools or None,
        skill_builder_consent_offer_tools=consent_offer_tools or None,
    )
    cfg.secret_values.update(collect_cfg_secret_values(cfg))
    return cfg


async def async_subagent_targets(
    db: AsyncSession,
    conv: Conversation,
    context: OrgContext,
    policy: RuntimePolicyV1,
    subagents: list[dict[str, Any]],
) -> tuple[AsyncSubagentTarget, ...]:
    """The connected subagents this conversation's agent may start in the background.

    Only an ordinary conversation made on the chat screen starts them: not a side chat,
    not the hidden room of independent work. The agent's editor names the subagents; the
    organization allows the feature; the installation accepts agent input.
    """
    chosen = policy.async_subagents.agents if policy.async_subagents else {}
    if (
        not chosen
        or not subagents
        or conv.source not in {"ui", "draft"}
        or conv.side_chat_parent_id is not None
        or not settings.inbox_agent_sources_enabled
        or (await effective_setting(db, AGENTS_ASYNC_SUBAGENTS, context)).value is not True
    ):
        return ()
    from app.agent_runtime.runtime_subagent_normalization import (
        _MOLDY_ACTOR_ID_KEY as MOLDY_ACTOR_ID_KEY,
    )

    candidates = {
        uuid.UUID(str(spec[MOLDY_ACTOR_ID_KEY]))
        for spec in subagents
        if str(spec.get(MOLDY_ACTOR_ID_KEY)) in chosen
    }
    eligible = {
        str(agent_id)
        for agent_id in await prepared_target_ids(db, context, candidates)
        if await supports_independent_chat_memory(db, context, agent_id)
    }
    return tuple(
        AsyncSubagentTarget(
            agent_id=str(spec[MOLDY_ACTOR_ID_KEY]),
            name=str(spec["name"]),
            description=str(spec.get("description") or ""),
            notify_parent=chosen[str(spec[MOLDY_ACTOR_ID_KEY])].notify_parent,
            update_strategy=chosen[str(spec[MOLDY_ACTOR_ID_KEY])].update_strategy,
        )
        for spec in subagents
        if str(spec.get(MOLDY_ACTOR_ID_KEY)) in eligible
    )
