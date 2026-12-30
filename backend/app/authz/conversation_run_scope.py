"""Run metadata and creation inherit the conversation's exact private boundary."""

from collections.abc import Collection
from dataclasses import dataclass
from uuid import UUID

from sqlalchemy import and_, or_, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.sql.elements import ColumnElement

from app.authz.execution_lock_cursor import ExecutionProofError, LockClass
from app.authz.org_context import OrgContext
from app.authz.organization_execution_gateway import (
    acquire_execution_proof,
    held_conversation,
    lock_row,
)
from app.authz.organization_execution_locks import execution_conversation_predicate
from app.authz.organization_execution_proof import live_proof
from app.authz.private_actor import require_private_actor
from app.authz.room_execution_context import RoomExecutionContext
from app.authz.run_agent_loader import run_agent_scope_predicate
from app.authz.scoping import private_scope_predicate, same_private_scope
from app.exceptions import AppError
from app.models.agent import Agent
from app.models.agent_api import AgentApiRun
from app.models.agent_trigger_run import AgentTriggerRun
from app.models.conversation import Conversation
from app.models.conversation_run import ConversationRun
from app.models.spend_event import SpendEvent
from app.models.token_usage import TokenUsage


def settled_image_charge_predicate(ctx: OrgContext, receipt_id: UUID) -> ColumnElement[bool]:
    return and_(
        SpendEvent.tenant_id == ctx.tenant_id,
        SpendEvent.org_id == ctx.org_id,
        SpendEvent.user_id == ctx.user_id,
        SpendEvent.event_id == receipt_id,
        SpendEvent.settled_at.is_not(None),
        SpendEvent.purpose == "image_description",
    )


def settled_chat_charge_predicate(conversation: Conversation) -> ColumnElement[bool]:
    """Only the owner's agent calls in this conversation, excluding auxiliary charges."""
    return and_(
        TokenUsage.conversation_id == conversation.id,
        TokenUsage.tenant_id == conversation.tenant_id,
        TokenUsage.org_id == conversation.org_id,
        TokenUsage.caller_user_id == conversation.user_id,
        TokenUsage.agent_id == conversation.agent_id,
        TokenUsage.run_id.is_not(None),
        SpendEvent.tenant_id == TokenUsage.tenant_id,
        SpendEvent.org_id == TokenUsage.org_id,
        SpendEvent.user_id == TokenUsage.caller_user_id,
        SpendEvent.agent_id == TokenUsage.agent_id,
        SpendEvent.settled_at.is_not(None),
    )


def settled_answer_charge_predicate(
    conversation: Conversation, receipts: Collection[UUID]
) -> ColumnElement[bool]:
    return and_(
        SpendEvent.tenant_id == conversation.tenant_id,
        SpendEvent.org_id == conversation.org_id,
        SpendEvent.user_id == conversation.user_id,
        SpendEvent.event_id.in_(receipts),
        SpendEvent.settled_at.is_not(None),
    )


@dataclass(frozen=True, slots=True)
class RunConversationTarget:
    conversation_id: UUID
    agent_id: UUID
    context: OrgContext


@dataclass(frozen=True, slots=True)
class RunExecutionTarget:
    run_id: UUID
    conversation: RunConversationTarget


async def lock_executable_run(
    db: AsyncSession, target: RunExecutionTarget
) -> ConversationRun | None:
    context = target.conversation.context
    if isinstance(context, RoomExecutionContext) and context.run_id != target.run_id:
        return None
    conversation = await lock_run_conversation(db, target.conversation)
    if conversation is None:
        return None
    proof = live_proof(db)
    if proof is None:
        return None
    return await lock_row(
        db,
        proof.cursor,
        LockClass.RUN,
        target.run_id,
        select(ConversationRun)
        .where(
            ConversationRun.id == target.run_id,
            ConversationRun.conversation_id == conversation.id,
            ConversationRun.agent_id == target.conversation.agent_id,
            private_run_predicate(target.conversation.context),
        )
        .with_for_update(),
    )


def private_run_predicate(context: OrgContext) -> ColumnElement[bool]:
    scoped_conversation = (
        select(Conversation.id)
        .where(
            Conversation.id == ConversationRun.conversation_id,
            Conversation.user_id == ConversationRun.user_id,
            execution_conversation_predicate(context),
        )
        .exists()
    )
    if isinstance(context, RoomExecutionContext):
        return and_(
            scoped_conversation,
            ConversationRun.id == context.run_id,
            ConversationRun.agent_id == context.agent_id,
            private_scope_predicate(ConversationRun, context),
        )
    return scoped_conversation


def owned_run_predicate(context: OrgContext) -> ColumnElement[bool]:
    """Owner match for run rows read under their already scoped private Conversation."""
    return ConversationRun.user_id == context.user_id


def same_conversation_predicate(run: type[ConversationRun]) -> ColumnElement[bool]:
    """The runs its owner has in the conversation of ``run``."""
    return and_(
        ConversationRun.conversation_id == run.conversation_id,
        ConversationRun.tenant_id == run.tenant_id,
        ConversationRun.user_id == run.user_id,
    )


def origin_conversation_scope(run: ConversationRun) -> ColumnElement[bool]:
    """An old run with neither scope id inherits the exact conversation it belongs to."""
    scope = (
        Conversation.user_id == run.user_id
        if run.org_id is None and run.tenant_id is None
        else same_private_scope(Conversation, run)
    )
    return and_(
        Conversation.id == run.conversation_id, Conversation.agent_id == run.agent_id, scope
    )


def run_parent_conversation_scope() -> ColumnElement[bool]:
    """Scope a candidate ancestor to the already bound conversation, including legacy rows."""
    return and_(
        ConversationRun.conversation_id == Conversation.id,
        ConversationRun.agent_id == Conversation.agent_id,
        or_(
            same_private_scope(ConversationRun, Conversation),
            and_(
                ConversationRun.user_id == Conversation.user_id,
                ConversationRun.org_id.is_(None),
                ConversationRun.tenant_id.is_(None),
            ),
        ),
    )


def origin_envelope_scope(
    envelope: type[AgentApiRun] | type[AgentTriggerRun],
) -> ColumnElement[bool]:
    """The business envelope inherits its organization from this exact conversation."""
    return and_(
        envelope.conversation_id == Conversation.id,
        envelope.user_id == Conversation.user_id,
        or_(envelope.tenant_id.is_(None), envelope.tenant_id == Conversation.tenant_id),
    )


def resume_parent_predicate(child: type[ConversationRun]) -> ColumnElement[bool]:
    return and_(
        child.parent_run_id == ConversationRun.id,
        child.conversation_id == ConversationRun.conversation_id,
        child.user_id == ConversationRun.user_id,
    )


async def lock_run_conversation(
    db: AsyncSession, target: RunConversationTarget
) -> Conversation | None:
    """Lock a run's Conversation through the canonical execution gateway.

    Acquires (or reuses) this transaction's execution proof covering the
    Agent tree and Conversation; authority failures keep returning ``None``.
    """
    try:
        await require_private_actor(db, target.context)
        await acquire_execution_proof(
            db,
            target.context,
            root_agent_id=target.agent_id,
            conversation_ids=(target.conversation_id,),
        )
    except AppError as error:
        if isinstance(target.context, RoomExecutionContext) and (
            error.code == "ROOM_READ_ONLY" or error.status == 409 or error.status == 503
        ):
            raise
        return None
    except ExecutionProofError:
        return None
    conversation = held_conversation(db, target.conversation_id, context=target.context)
    if conversation is None or conversation.agent_id != target.agent_id:
        return None
    agent_in_scope = await db.scalar(
        select(Agent.id)
        .where(
            Agent.id == target.agent_id,
            run_agent_scope_predicate(target.context),
        )
        .execution_options(autoflush=False)
    )
    return conversation if agent_in_scope is not None else None
