"""Bind an editing Assistant panel to a private, durable conversation."""

from uuid import UUID, uuid5

from fastapi import Request
from sqlalchemy.ext.asyncio import AsyncSession

from app.agent_runtime.run_secrets import collect_cfg_secret_values
from app.agent_runtime.runtime_config import AssistantGraphConfig
from app.agent_runtime.runtime_policy import ResolvedRuntimePolicy
from app.authz.agent_delegations import commit_and_apply
from app.authz.conversation_agent_checks import current_authz
from app.authz.conversation_scope import require_private_conversation
from app.authz.org_context import OrgContext
from app.authz.organization_execution_gateway import (
    acquire_execution_proof,
    require_execution_prefix,
)
from app.authz.organization_execution_prefix import mark_org_writer
from app.authz.resource_lifecycle import LifecycleChange, on_resource_created
from app.authz.service import AuthzService
from app.database import platform_session
from app.dependencies import CurrentUser
from app.error_codes import conversation_not_found, system_llm_not_configured
from app.exceptions import ConflictError, ValidationError
from app.llm_gateway.system_chat import role_route
from app.models.agent import AGENT_RUNTIME_PROFILE_ASSISTANT_EDIT, Agent
from app.models.conversation import ASSISTANT_EDIT_SOURCE, Conversation
from app.schemas.assistant import (
    AssistantConversationResponse,
    AssistantPanel,
    ManualAgentHandoffRequest,
    ManualAgentHandoffResponse,
)
from app.services import agent_access_views, agent_creation_service, audit_service, chat_service
from app.services.ag_ui_request_digest import ag_ui_request_digest
from app.services.ag_ui_start_input import validate_chat_text
from app.services.private_chat_carrier import carrier_id, ensure_carrier
from app.services.system_credential_resolver import (
    SystemModelNotConfiguredError,
    resolve_system_model,
)


def _conversation_id(context: OrgContext, target: UUID, panel: str) -> UUID:
    return uuid5(context.org_id, f"moldy/assistant/{context.user_id}/{target}/{panel}")


def _descriptor(conversation: Conversation, runtime_id: UUID) -> AssistantConversationResponse:
    return AssistantConversationResponse(
        conversation_id=conversation.id,
        runtime_agent_id=runtime_id,
        initial_message=conversation.assistant_initial_text,
    )


async def require_assistant_conversation(
    db: AsyncSession,
    conversation: Conversation,
    context: OrgContext,
    authz: AuthzService | None = None,
) -> UUID:
    target, panel = conversation.assistant_target_id, conversation.assistant_panel
    if (
        conversation.source != ASSISTANT_EDIT_SOURCE
        or conversation.agent_id != carrier_id(context, "assistant-edit")
        or target is None
        or panel not in ("settings", "global")
        or conversation.id != _conversation_id(context, target, panel)
    ):
        raise conversation_not_found()
    visible = await agent_access_views.authorized_agent(
        db,
        authz or current_authz(),
        context,
        target,
        "can_edit",
        not_found=conversation_not_found(),
    )
    if visible.archived_at is not None:
        raise conversation_not_found()
    return target


async def bind_assistant_conversation(
    db: AsyncSession,
    context: OrgContext,
    authz: AuthzService,
    *,
    target: UUID,
    panel: AssistantPanel,
) -> AssistantConversationResponse:
    await agent_access_views.authorized_agent(db, authz, context, target, "can_edit")
    runtime_id = carrier_id(context, "assistant-edit")
    await acquire_execution_proof(db, context, root_agent_id=runtime_id)
    conversation_id = _conversation_id(context, target, panel)
    existing = await db.get(Conversation, conversation_id)
    if existing is not None:
        existing = await require_private_conversation(db, conversation_id, context)
        return _descriptor(existing, runtime_id)
    conversation, change = await _create_conversation(db, context, authz, target, panel)
    await require_assistant_conversation(db, conversation, context, authz)
    result = _descriptor(conversation, runtime_id)
    await commit_and_apply(db, authz, change)
    return result


async def _create_conversation(
    db: AsyncSession, context: OrgContext, authz: AuthzService, target: UUID, panel: AssistantPanel
) -> tuple[Conversation, LifecycleChange]:
    runtime_id = carrier_id(context, "assistant-edit")
    await acquire_execution_proof(db, context, root_agent_id=runtime_id)
    agent, change = await ensure_carrier(
        db,
        context,
        authz,
        agent_id=runtime_id,
        runtime_profile=AGENT_RUNTIME_PROFILE_ASSISTANT_EDIT,
        name="에이전트 설정 Assistant",
        prompt="Moldy agent configuration assistant",
    )
    conversation = await chat_service.create_conversation(
        db,
        agent.id,
        context=context,
        source=ASSISTANT_EDIT_SOURCE,
        conversation_id=_conversation_id(context, target, panel),
    )
    conversation.assistant_target_id = target
    conversation.assistant_panel = panel
    return conversation, change


async def create_manual_handoff(
    db: AsyncSession,
    context: OrgContext,
    authz: AuthzService,
    user: CurrentUser,
    request: Request,
    data: ManualAgentHandoffRequest,
) -> ManualAgentHandoffResponse:
    validate_chat_text(data.content)
    if not data.content.strip() or data.agent.template_id is not None:
        raise ValidationError(
            "INVALID_MANUAL_HANDOFF", "직접 만들 에이전트의 첫 메시지를 입력해주세요."
        )
    mark_org_writer(db)
    await require_execution_prefix(db, context)
    await authz.require_cap(context, "cap_create_agent", legacy=True)
    target = uuid5(context.org_id, f"moldy/manual-agent/{context.user_id}/{data.client_request_id}")
    conversation_id = _conversation_id(context, target, "settings")
    runtime_id = carrier_id(context, "assistant-edit")
    digest = ag_ui_request_digest(data.model_dump(mode="json"))
    existing = await db.get(Conversation, conversation_id)
    if existing is not None:
        existing = await require_private_conversation(db, conversation_id, context)
        if existing.assistant_creation_digest != digest:
            raise ConflictError(
                "MANUAL_HANDOFF_CONFLICT", "같은 요청으로 다른 설정을 제출할 수 없습니다."
            )
        return ManualAgentHandoffResponse(
            agent_id=target, **_descriptor(existing, runtime_id).model_dump()
        )

    agent = await agent_creation_service.create_agent(db, data.agent, context, agent_id=target)
    await audit_service.record_self_event(
        db,
        user,
        action="agent.create",
        target_type="agent",
        target_id=agent.id,
        target_name=agent.name,
        request=request,
        metadata={"source": "manual_assistant"},
    )
    created = await on_resource_created(db, agent, mode=authz.mode)
    conversation, change = await _create_conversation(db, context, authz, agent.id, "settings")
    conversation.assistant_creation_digest = digest
    conversation.assistant_initial_text = data.content
    result = ManualAgentHandoffResponse(
        agent_id=agent.id, **_descriptor(conversation, runtime_id).model_dump()
    )
    await commit_and_apply(db, authz, created, change)
    return result


async def resolve_assistant_graph_config(
    db: AsyncSession,
    conversation: Conversation,
    agent: Agent,
    context: OrgContext,
    policy: ResolvedRuntimePolicy,
    *,
    checkpoint_id: str | None,
) -> AssistantGraphConfig:
    target = await require_assistant_conversation(db, conversation, context)
    if agent.runtime_profile != AGENT_RUNTIME_PROFILE_ASSISTANT_EDIT:
        raise conversation_not_found()
    try:
        async with platform_session("system_llm.resolve") as platform:
            model = await resolve_system_model(
                platform, "text_primary", tenant_id=context.tenant_id
            )
    except SystemModelNotConfiguredError:
        raise system_llm_not_configured() from None
    from app.agent_runtime.assistant.assistant_agent import compile_assistant

    cfg = AssistantGraphConfig(
        provider=model.provider,
        model_name=model.model_name,
        api_key=model.api_key,
        base_url=model.base_url,
        system_model_route=await role_route(db, context.tenant_id, model, "assistant"),
        system_prompt=agent.system_prompt,
        tools_config=[],
        thread_id=str(conversation.id),
        org_context=context,
        runtime_policy=policy,
        agent_id=str(agent.id),
        agent_name=agent.name,
        agent_owner_user_id=str(agent.user_id),
        user_id=str(context.user_id),
        caller_user_id=str(context.user_id),
        checkpoint_id=checkpoint_id,
        run_path="assistant_edit",
        runtime_profile=AGENT_RUNTIME_PROFILE_ASSISTANT_EDIT,
        target_agent_id=target,
        compile_graph=compile_assistant,
    )
    cfg.secret_values.update(collect_cfg_secret_values(cfg))
    return cfg
