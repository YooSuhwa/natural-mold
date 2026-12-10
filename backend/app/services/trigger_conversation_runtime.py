from __future__ import annotations

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.agent_runtime.runtime_policy import ResolvedRuntimePolicy
from app.authz.org_context import OrgContext
from app.authz.trigger_scope import schedule_conversation_predicate
from app.error_codes import conversation_not_found, trigger_not_found
from app.models.agent_trigger import AgentTrigger
from app.models.conversation import Conversation
from app.schemas.conversation_scope import ConversationPolicyTarget
from app.services.conversation_runtime_policy import (
    ensure_conversation_runtime_policy as _ensure_conversation_runtime_policy,
)


async def resolve_schedule_conversation(
    db: AsyncSession, trigger: AgentTrigger, context: OrgContext
) -> Conversation:
    from app.services.chat.conversations import create_conversation

    if (trigger.user_id, trigger.org_id, trigger.tenant_id) != (
        context.user_id,
        context.org_id,
        context.tenant_id,
    ):
        raise trigger_not_found()
    if trigger.conversation_policy == "selected_conversation":
        reference = trigger.target_conversation_id
        if reference is None:
            raise conversation_not_found()
    elif trigger.conversation_policy != "new_per_run":
        reference = trigger.schedule_conversation_id
    else:
        reference = None
    if reference is not None:
        conversation = await db.scalar(
            select(Conversation)
            .where(
                Conversation.id == reference,
                schedule_conversation_predicate(context, trigger.agent_id),
            )
            .execution_options(autoflush=False)
        )
        if conversation is None:
            raise conversation_not_found()
        return conversation
    conversation = await create_conversation(
        db, trigger.agent_id, f"스케줄: {trigger.name}", context=context
    )
    conversation.last_activity_source = "schedule"
    if trigger.conversation_policy != "new_per_run":
        trigger.schedule_conversation_id = conversation.id
    await db.flush()
    return conversation


async def ensure_schedule_conversation_runtime_policy(
    db: AsyncSession, target: ConversationPolicyTarget
) -> ResolvedRuntimePolicy:
    """Snapshot policy for the explicitly scoped trigger conversation."""
    _, _, runtime_policy = await _ensure_conversation_runtime_policy(db, target)
    return runtime_policy
