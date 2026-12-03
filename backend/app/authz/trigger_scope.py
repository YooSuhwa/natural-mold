"""Validate detached Trigger roots and references before claiming a durable run.

At fire time the trigger owner must still hold ``agent#can_run`` (plan 11.6, D-06),
decided by the process service (``runtime_authz()``; legacy: no-op). A denial is an
``AppError``; outside legacy the claim records it as a BLOCKED run (F-08). An owner
whose account or membership no longer resolves raises ``DispatchBlockedError``
(``owner_left`` / ``org_archived`` / ``tenant_suspended``, same code and status).
"""

from uuid import UUID

from sqlalchemy import and_, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.sql.elements import ColumnElement

from app.authz import runtime
from app.authz.conversation_agent_checks import require_agent_run
from app.authz.dispatch_block import owner_unavailable
from app.authz.org_context import OrgContext
from app.authz.private_actor import PrivateResourceActor, resolve_private_actor
from app.authz.scoping import private_scope_predicate
from app.error_codes import conversation_not_found, trigger_not_found
from app.exceptions import AppError
from app.models.agent import Agent
from app.models.agent_trigger import AgentTrigger
from app.models.agent_trigger_run import AgentTriggerRun
from app.models.conversation import ROOM_SOURCE, Conversation
from app.models.conversation_run import ConversationRun


def personal_trigger_predicate(context: OrgContext) -> ColumnElement[bool]:
    """Private schedules cannot expose a Room through a stored conversation reference."""
    room = (
        select(Conversation.id)
        .where(
            Conversation.source == ROOM_SOURCE,
            Conversation.id.in_(
                (AgentTrigger.schedule_conversation_id, AgentTrigger.target_conversation_id)
            ),
        )
        .correlate(AgentTrigger)
        .exists()
    )
    return and_(private_scope_predicate(AgentTrigger, context), ~room)


def schedule_conversation_predicate(context: OrgContext, agent_id: UUID) -> ColumnElement[bool]:
    return and_(
        private_scope_predicate(Conversation, context),
        Conversation.agent_id == agent_id,
        Conversation.source != ROOM_SOURCE,
    )


def trigger_runs_of_owner(trigger_id: UUID, user_id: UUID) -> ColumnElement[bool]:
    """Scope a trigger's execution history to the owner of its authorized parent."""
    room_run = (
        select(ConversationRun.id)
        .join(Conversation, Conversation.id == ConversationRun.conversation_id)
        .where(
            ConversationRun.id == AgentTriggerRun.conversation_run_id,
            Conversation.source == ROOM_SOURCE,
        )
        .exists()
    )
    return and_(
        AgentTriggerRun.trigger_id == trigger_id,
        AgentTriggerRun.user_id == user_id,
        # A firing can have no conversation yet or predate the durable run envelope.
        ~AgentTriggerRun.conversation.has(Conversation.source == ROOM_SOURCE),
        ~room_run,
    )


async def require_trigger_actor(db: AsyncSession, trigger: AgentTrigger) -> OrgContext:
    """No private run/counter/conversation writes precede successful validation."""
    with db.no_autoflush:
        try:
            context = await resolve_private_actor(
                db, PrivateResourceActor(trigger.user_id, trigger.org_id, trigger.tenant_id)
            )
        except AppError as exc:
            raise owner_unavailable(exc) from exc
        agent_id = await db.scalar(
            select(Agent.id).where(
                Agent.id == trigger.agent_id, private_scope_predicate(Agent, context)
            )
        )
        if agent_id is None:
            raise trigger_not_found()
        if (
            trigger.conversation_policy == "selected_conversation"
            and not trigger.target_conversation_id
        ):
            raise conversation_not_found()
        for reference in (trigger.schedule_conversation_id, trigger.target_conversation_id):
            if reference is None:
                continue
            conversation_id = await db.scalar(
                select(Conversation.id).where(
                    Conversation.id == reference,
                    schedule_conversation_predicate(context, agent_id),
                )
            )
            if conversation_id is None:
                raise conversation_not_found()
    await require_agent_run(context, agent_id, authz=runtime.runtime_authz())
    return context
