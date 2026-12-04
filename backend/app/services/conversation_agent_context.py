"""Conversation AgentConfig resolution extracted from ``conversation_stream_service``."""

from __future__ import annotations

import uuid
from typing import Any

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
    AgentRunSource,
    make_agent_runtime_name,
    resolve_agent_run_identity,
)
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
from app.conversation_gate.room_instructions import read_run_instructions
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
from app.models.agent import (
    AGENT_RUNTIME_PROFILE_ASSISTANT_EDIT,
    AGENT_RUNTIME_PROFILE_BUILDER,
    AGENT_RUNTIME_PROFILE_SKILL_BUILDER,
    AGENT_RUNTIME_PROFILE_STANDARD,
    AGENT_RUNTIME_PROFILE_WORKFLOW_EDIT,
)
from app.models.conversation import (
    AGENT_BUILDER_SOURCE,
    ASSISTANT_EDIT_SOURCE,
    INDEPENDENT_JOB_SOURCE,
    PRIVATE_CHAT_SOURCES,
    WORKFLOW_EDIT_SOURCE,
    Conversation,
)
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


async def resolve_agent_context(
    db: AsyncSession,
    conversation_id: uuid.UUID,
    user: CurrentUser,
    *,
    context: OrgContext,
    checkpoint_id: str | None = None,
    include_subagents: bool = True,
    room_text_policy: GatePolicy | None = None,
) -> AgentConfig:
    """conversation + agent -> AgentConfig; ``include_subagents=False`` skips legacy children."""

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

    agent = await runnable_agent(db, agent, context)  # F-03: no broken links (10.6)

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

    identity = resolve_agent_run_identity(
        agent_id=agent.id,
        agent_owner_user_id=agent.user_id,
        runtime_name=agent.runtime_name or make_agent_runtime_name(agent.id),
        identity_mode=agent.identity_mode,
        source=context.root_source
        if isinstance(context, RoomExecutionContext)
        else AgentRunSource.CHAT,
        caller_user_id=context.human_caller
        if isinstance(context, RoomExecutionContext)
        else user.id,
    )

    api_key = await stream_attr("resolve_llm_api_key_for_agent")(
        db, agent, AgentCredentialAccess(context, identity)
    )
    llm_credential_scope = resolved_llm_credential_scope()
    used_credential_id = resolved_llm_credential_id()
    used_credential_version = resolved_llm_credential_version() if room else None
    base_url = agent.model.base_url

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
        record_credential_ids=room,
    )
    provider_api_keys: dict[str, str | None] | None = (
        {agent.model.provider: api_key} if api_key else None
    )

    effective_prompt = chat_service.build_effective_prompt(agent)
    if not room:
        effective_prompt = stream_attr("with_user_display_name_context")(effective_prompt, user)

    # Decided once per run: a run keeps the graph it was built with (``app.feature_settings``).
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
        org_context=context,
        provider=agent.model.provider,
        independent_job=conv.source == INDEPENDENT_JOB_SOURCE,
        memory_writes_allowed=not room and conv.source not in PRIVATE_CHAT_SOURCES,
        model_name=agent.model.model_name,
        api_key=api_key,
        base_url=base_url,
        system_prompt=effective_prompt,
        room_instructions=await read_run_instructions(db, context) if room else None,
        tools_config=runtime.tools_config,
        conversation_gate=room_text_policy,
        access_plan=runtime.plan,
        thread_id=str(conversation_id),
        runtime_policy=runtime_policy,
        model_params=agent.model_params,
        middleware_configs=agent.middleware_configs,
        agent_skills=runtime.agent_skills or None,
        agent_id=str(agent.id),
        agent_name=agent.name,
        provider_api_keys=provider_api_keys,
        cost_per_input_token=(
            float(agent.model.cost_per_input_token) if agent.model.cost_per_input_token else None
        ),
        cost_per_output_token=(
            float(agent.model.cost_per_output_token) if agent.model.cost_per_output_token else None
        ),
        context_window=agent.model.context_window,
        user_id=str(user.id),
        model_id=str(agent.model.id) if agent.model else None,
        llm_credential_id=(
            str(agent.llm_credential.id) if agent.llm_credential is not None else None
        ),
        llm_credential_scope=llm_credential_scope,
        resolved_model_credential_id=used_credential_id,
        resolved_model_credential_version=used_credential_version,
        model_default_credential_id=(
            str(agent.model.default_credential_id)
            if room and agent.model.default_credential_id
            else None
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
    from app.workflows.chat_tool import specs_for_agent

    if not room:
        cfg.workflow_tools = await specs_for_agent(db, context, agent.id)
    # Ordinary conversations only: a side chat or the hidden room of independent work
    # neither searches nor is found.
    cfg.past_conversations = (
        conv.source == "ui"
        and runtime_policy.effective.past_conversations
        and (await effective_setting(db, CHAT_PAST_CONVERSATIONS, context)).value is True
    )
    # The same conversations the agent can look up; the target's side is the user's choice.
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
        cfg.subagents_config, cfg.subagent_display_names = await build_subagents_config(
            agent,
            db=db,
            parent_cfg=cfg,
            is_trigger_mode=False,
        )
        cfg.async_subagents = await async_subagent_targets(
            db, conv, context, runtime_policy.effective, cfg.subagents_config
        )
    # ``.update`` (not ``=``) so the subagent secrets already unioned into the
    # set by ``build_subagents_config`` above survive (ADR-021 H1).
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

    # F-13: session owner + target decision (skill can_edit / cap_create_skill).
    session = await load_skill_builder_run_session(db, conv.id, context)
    if session is None:
        # 빌더 대화인데 매칭 세션이 없거나 남의 세션 — 접근 불가로 통일
        # (enumeration-safe 404).
        raise conversation_not_found()

    if session.draft_workspace_path is not None and (
        session.draft_workspace_path != skill_draft_workspace.workspace_storage_path(session.id)
    ):
        raise conversation_not_found()

    try:
        resolved = await resolve_system_model(db, "text_primary")
    except SystemModelNotConfiguredError as exc:
        raise system_llm_not_configured() from exc

    if not session.draft_workspace_path:
        # start v2가 항상 채우지만, 방어적으로 재생성 (멱등).
        session.draft_workspace_path = skill_draft_workspace.create_workspace(session.id)
        await db.flush()

    # AD-4 — 세션 동의를 정책 제외 목록으로 스레딩. 드래프트가 지금
    # ``requires_network`` 상태면 기록된 동의가 있어도 무시한다 (동의 이후
    # 드래프트가 네트워크 요구로 바뀌었을 수 있음 — 매 resolve 재검증).
    from app.agent_runtime.skill_builder.tools import SESSION_CONSENT_ELIGIBLE_TOOLS

    consented_tools: list[str] = []
    consent_offer_tools: list[str] = []
    if not skill_draft_workspace.draft_requires_network(session.draft_workspace_path):
        consented_tools = sorted(
            name for name in (session.tool_consents or {}) if name in SESSION_CONSENT_ELIGIBLE_TOOLS
        )
        # 아직 동의되지 않은 eligible 도구 → 승인 카드에 동의 옵션 노출.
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
        # 자리표시자 — ``_prepare_skill_builder_components`` 가 prompt.md로 교체.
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
