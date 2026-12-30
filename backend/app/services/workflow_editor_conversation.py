"""Private chat binding for an authorized workflow draft editor."""

from uuid import UUID, uuid5

from langchain_core.messages import AIMessage
from pydantic import ValidationError
from sqlalchemy.ext.asyncio import AsyncSession

from app.agent_runtime.checkpoint_messages import checkpoint_messages
from app.agent_runtime.conversation_checkpointer import loaded_conversation_checkpointer
from app.agent_runtime.runtime_config import WorkflowEditGraphConfig
from app.agent_runtime.runtime_policy import ResolvedRuntimePolicy
from app.authz.agent_delegations import commit_and_apply
from app.authz.conversation_scope import require_private_conversation
from app.authz.org_context import OrgContext
from app.authz.organization_execution_gateway import acquire_execution_proof
from app.authz.service import AuthzService
from app.database import platform_session
from app.error_codes import conversation_not_found, system_llm_not_configured
from app.exceptions import AppError
from app.models.agent import AGENT_RUNTIME_PROFILE_WORKFLOW_EDIT, Agent
from app.models.conversation import WORKFLOW_EDIT_SOURCE, Conversation
from app.models.workflow import Workflow
from app.schemas.workflow import WorkflowEditConversation, WorkflowEditProposal
from app.services import chat_service
from app.services.private_chat_carrier import carrier_id, ensure_carrier
from app.services.system_credential_resolver import (
    SystemModelNotConfiguredError,
    resolve_system_model,
)
from app.services.system_model_pricing import system_model_rates
from app.tenancy.checkpoint_audit import CHECKPOINT_TENANT_KEY
from app.workflows import service

WORKFLOW_PROPOSAL_DATA = "moldy_workflow_edit_proposal"


def _conversation_id(context: OrgContext, workflow_id: UUID) -> UUID:
    return uuid5(context.org_id, f"moldy/workflow-editor/{context.user_id}/{workflow_id}")


async def _active_draft(db: AsyncSession, context: OrgContext, workflow_id: UUID) -> Workflow:
    workflow = await service.get_workflow(db, context, workflow_id, permission="can_edit")
    if workflow.archived_at is not None:
        raise service.archived_workflow()
    return workflow


async def require_workflow_editor(
    db: AsyncSession, conversation: Conversation, context: OrgContext
) -> Workflow:
    workflow_id = conversation.workflow_edit_target_id
    if (
        conversation.source != WORKFLOW_EDIT_SOURCE
        or conversation.agent_id != carrier_id(context, "workflow-editor")
        or workflow_id is None
        or conversation.id != _conversation_id(context, workflow_id)
    ):
        raise conversation_not_found()
    try:
        return await _active_draft(db, context, workflow_id)
    except AppError as error:
        if error.status in (403, 404, 409):
            raise conversation_not_found() from None
        raise


async def bind_workflow_editor(
    db: AsyncSession, context: OrgContext, authz: AuthzService, workflow_id: UUID
) -> WorkflowEditConversation:
    await _active_draft(db, context, workflow_id)
    runtime_id = carrier_id(context, "workflow-editor")
    await acquire_execution_proof(db, context, root_agent_id=runtime_id)
    cid = _conversation_id(context, workflow_id)
    if await db.get(Conversation, cid) is not None:
        await require_private_conversation(db, cid, context)
        return WorkflowEditConversation(conversation_id=cid, runtime_agent_id=runtime_id)
    agent, change = await ensure_carrier(
        db,
        context,
        authz,
        agent_id=runtime_id,
        runtime_profile=AGENT_RUNTIME_PROFILE_WORKFLOW_EDIT,
        name="워크플로 AI 편집",
        prompt="Moldy workflow draft editor",
    )
    conversation = await chat_service.create_conversation(
        db, agent.id, context=context, source=WORKFLOW_EDIT_SOURCE, conversation_id=cid
    )
    conversation.workflow_edit_target_id = workflow_id
    await require_workflow_editor(db, conversation, context)
    await commit_and_apply(db, authz, change)
    return WorkflowEditConversation(conversation_id=cid, runtime_agent_id=runtime_id)


async def resolve_workflow_editor(
    db: AsyncSession,
    conversation: Conversation,
    agent: Agent,
    context: OrgContext,
    policy: ResolvedRuntimePolicy,
    *,
    checkpoint_id: str | None,
) -> WorkflowEditGraphConfig:
    workflow = await require_workflow_editor(db, conversation, context)
    if agent.runtime_profile != AGENT_RUNTIME_PROFILE_WORKFLOW_EDIT:
        raise conversation_not_found()
    try:
        async with platform_session("system_llm.resolve") as platform:
            model = await resolve_system_model(
                platform, "text_primary", tenant_id=context.tenant_id
            )
    except SystemModelNotConfiguredError:
        raise system_llm_not_configured() from None
    (input_rate, output_rate), (read_rate, write_rate) = await system_model_rates(
        db, context.tenant_id, model.model_name, provider=model.provider
    )
    return WorkflowEditGraphConfig(
        provider=model.provider,
        model_name=model.model_name,
        cost_per_input_token=float(input_rate) if input_rate is not None else None,
        cost_per_output_token=float(output_rate) if output_rate is not None else None,
        model_catalog={
            "cost_per_cache_read_token": read_rate,
            "cost_per_cache_write_token": write_rate,
        },
        api_key=model.api_key,
        base_url=model.base_url,
        llm_credential_scope="tenant" if model.tenant_credential else None,
        resolved_model_credential_id=str(model.credential_id) if model.credential_id else None,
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
        run_path=WORKFLOW_EDIT_SOURCE,
        runtime_profile=AGENT_RUNTIME_PROFILE_WORKFLOW_EDIT,
        workflow_id=workflow.id,
    )


async def read_workflow_edit_proposal(
    db: AsyncSession, context: OrgContext, workflow_id: UUID, proposal_id: UUID
) -> WorkflowEditProposal:
    cid = _conversation_id(context, workflow_id)
    conversation = await require_private_conversation(db, cid, context)
    saver = await loaded_conversation_checkpointer(conversation, context, db=db)
    saved = await saver.aget_tuple({"configurable": {"thread_id": str(cid), "checkpoint_ns": ""}})
    if saved is not None and saved.metadata.get(CHECKPOINT_TENANT_KEY) == str(context.tenant_id):
        for message in reversed(await checkpoint_messages(saver, saved)):
            if isinstance(message, AIMessage) and message.id == str(proposal_id):
                raw = message.additional_kwargs.get(WORKFLOW_PROPOSAL_DATA)
                if isinstance(raw, dict):
                    try:
                        proposal = WorkflowEditProposal.model_validate(raw)
                    except ValidationError:
                        raise conversation_not_found() from None
                    if proposal.proposal_id == proposal_id and proposal.kind == "proposal":
                        await require_workflow_editor(db, conversation, context)
                        return proposal
    raise conversation_not_found()
