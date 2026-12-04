"""Private conversation binding for the conversational builder's graph."""

from __future__ import annotations

import uuid

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.agent_runtime.builder_v3.state import initial_todos
from app.agent_runtime.runtime_config import BuilderGraphConfig
from app.agent_runtime.runtime_policy import ResolvedRuntimePolicy
from app.authz import registration
from app.authz.agent_delegations import commit_and_apply
from app.authz.builder_scope import lock_builder_transport, private_builder_session
from app.authz.conversation_agent_checks import current_authz
from app.authz.org_context import OrgContext
from app.authz.organization_execution_gateway import acquire_execution_proof
from app.authz.scoping import private_scope_predicate
from app.authz.service import AuthzService
from app.error_codes import conversation_not_found, session_not_found
from app.exceptions import ConflictError
from app.models.agent import AGENT_RUNTIME_PROFILE_BUILDER, Agent
from app.models.builder_session import BuilderSession
from app.models.conversation import AGENT_BUILDER_SOURCE, Conversation
from app.services import chat_service
from app.services.builder_legacy_history import legacy_builder_pause, record_legacy_builder_pause
from app.services.builder_session_service import (
    _get_default_model_name,
    _get_middlewares_catalog,
    get_session,
)
from app.services.private_chat_carrier import carrier_id, ensure_carrier
from app.services.tool_service import get_tools_catalog


def builder_carrier_id(context: OrgContext) -> uuid.UUID:
    return carrier_id(context, "agent-builder")


async def require_unbound_builder_session(
    db: AsyncSession, session_id: uuid.UUID, context: OrgContext
) -> BuilderSession:
    session = await get_session(db, session_id, context)
    if session is None:
        raise session_not_found()
    await lock_builder_transport(db, session_id)
    await db.refresh(session)
    if session.conversation_id is not None or session.id.version == 5:
        raise ConflictError("BUILDER_CHAT_BOUND", "빌더 대화가 AG-UI로 전환되었습니다.")
    return session


async def bind_builder_conversation(
    db: AsyncSession, session_id: uuid.UUID, context: OrgContext, authz: AuthzService
) -> BuilderSession:
    if await get_session(db, session_id, context) is None:
        raise session_not_found()
    await authz.require_cap(context, "cap_create_agent", legacy=True)
    await registration.admit(db, context, "agent")
    carrier_id = builder_carrier_id(context)
    await acquire_execution_proof(db, context, root_agent_id=carrier_id)
    session = await db.scalar(
        select(BuilderSession)
        .where(
            BuilderSession.id == session_id,
            private_builder_session(context),
        )
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    if session is None:
        raise session_not_found()
    if session.conversation_id is not None:
        return session
    await lock_builder_transport(db, session.id)
    paused = await legacy_builder_pause(db, session, context)

    carrier, change = await ensure_carrier(
        db,
        context,
        authz,
        agent_id=carrier_id,
        runtime_profile=AGENT_RUNTIME_PROFILE_BUILDER,
        name="에이전트 빌더",
        prompt="Moldy conversational agent builder",
    )

    # The original graph already uses the authorized session UUID as its thread key.
    # Reusing that UUID lets the standard conversation reader restore its checkpoints.
    conversation = await chat_service.create_conversation(
        db,
        carrier.id,
        context=context,
        source=AGENT_BUILDER_SOURCE,
        conversation_id=session.id,
        title=chat_service.conversation_title_from_content(session.user_request),
    )
    session.conversation_id = conversation.id
    if paused is not None:
        await db.flush([session])
        await record_legacy_builder_pause(db, conversation, context, paused)
    await commit_and_apply(db, authz, change)
    await db.refresh(session)
    return session


async def require_builder_conversation(
    db: AsyncSession,
    conversation: Conversation,
    context: OrgContext,
    *,
    authz: AuthzService | None = None,
) -> BuilderSession:
    """Revalidate the bound purpose and actor for every ingress and worker."""
    carrier_id = builder_carrier_id(context)
    if conversation.source != AGENT_BUILDER_SOURCE or conversation.agent_id != carrier_id:
        raise conversation_not_found()
    session = await db.scalar(
        select(BuilderSession).where(
            BuilderSession.id == conversation.id,
            BuilderSession.conversation_id == conversation.id,
            private_scope_predicate(BuilderSession, context),
        )
    )
    if session is None:
        raise conversation_not_found()
    await (authz or current_authz()).require_cap(context, "cap_create_agent", legacy=True)
    await registration.admit(db, context, "agent")
    return session


async def resolve_builder_graph_config(
    db: AsyncSession,
    conversation: Conversation,
    agent: Agent,
    context: OrgContext,
    policy: ResolvedRuntimePolicy,
    *,
    checkpoint_id: str | None,
) -> BuilderGraphConfig:
    session = await require_builder_conversation(db, conversation, context)
    if agent.runtime_profile != AGENT_RUNTIME_PROFILE_BUILDER or agent.model is None:
        raise conversation_not_found()
    return BuilderGraphConfig(
        provider=agent.model.provider,
        model_name=agent.model.model_name,
        api_key=None,
        base_url=None,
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
        model_id=str(agent.model_id),
        checkpoint_id=checkpoint_id,
        run_path="agent_builder",
        runtime_profile=AGENT_RUNTIME_PROFILE_BUILDER,
        initial_state={
            "session_id": str(session.id),
            "user_id": str(context.user_id),
            "org_id": str(context.org_id),
            "tenant_id": str(context.tenant_id),
            "tools_catalog": await get_tools_catalog(db, context),
            "middlewares_catalog": _get_middlewares_catalog(),
            "default_model_name": await _get_default_model_name(db),
            "current_phase": 1,
            "todos": initial_todos(),
        },
    )
