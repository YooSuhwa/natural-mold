"""Private conversation scope is independent of its agent's owner or existence."""

from uuid import UUID

from sqlalchemy import ColumnElement, and_, false, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.authz.org_context import OrgContext
from app.authz.organization_execution_locks import (
    execution_conversation_predicate,
    extend_proof_conversation,
    held_conversation,
    matches_execution_conversation,
)
from app.authz.organization_execution_proof import execution_scope, live_proof
from app.authz.private_actor import (
    PrivateResourceActor,
    private_actor_current_predicate,
    require_private_actor,
    resolve_private_actor,
)
from app.authz.published_conversation import PublishedConversationContext
from app.authz.room_execution_context import RoomExecutionContext
from app.authz.scoping import private_scope_predicate
from app.error_codes import agent_not_found, conversation_not_found
from app.exceptions import AppError
from app.models.conversation import (
    DEDICATED_CHAT_SOURCES,
    INDEPENDENT_JOB_SOURCE,
    ROOM_SOURCE,
    Conversation,
)
from app.models.organization import Organization, Tenant
from app.models.user import User


async def readable_conversation(
    db: AsyncSession, conversation: Conversation | None, context: OrgContext
) -> Conversation | None:
    """Check a background child's live delegation after its normal ownership lookup."""
    if conversation is None:
        return None
    if isinstance(context, RoomExecutionContext):
        if not matches_execution_conversation(conversation, context):
            return None
        from app.authz.room_execution_scope import (
            recheck_room_execution,
            recheck_room_execution_locked,
        )

        try:
            proof = live_proof(db)
            if proof is None:
                await recheck_room_execution(db, context)
            elif proof.scope == execution_scope(context):
                await recheck_room_execution_locked(db, context)
            else:
                return None
        except AppError as error:
            if error.status not in (403, 404):
                raise
            return None
        return conversation
    if conversation.source == ROOM_SOURCE:
        return None
    if isinstance(context, PublishedConversationContext):
        return (
            conversation
            if (
                conversation.id == context.published_conversation_id
                and conversation.user_id == context.user_id
                and conversation.org_id == context.org_id
                and conversation.tenant_id == context.tenant_id
                and conversation.source not in DEDICATED_CHAT_SOURCES
            )
            else None
        )
    if conversation.source == INDEPENDENT_JOB_SOURCE:
        from app.services.independent_job_runs import can_read_independent_child_conversation

        if not await can_read_independent_child_conversation(
            db, conversation_id=conversation.id, context=context
        ):
            return None
    if conversation.source in DEDICATED_CHAT_SOURCES:
        from app.services.private_chat_authority import require_dedicated_chat_authority

        try:
            await require_dedicated_chat_authority(db, conversation, context)
        except AppError as error:
            if error.status not in (403, 404):
                raise
            return None
    return conversation


async def can_read_conversation_run_id(
    db: AsyncSession, conversation: Conversation, run_id: UUID | None, context: OrgContext
) -> bool:
    """Ordinary conversations allow legacy traces; child reads require a managed run ID."""
    if isinstance(context, RoomExecutionContext):
        return (
            run_id is not None
            and run_id == context.run_id
            and await readable_conversation(db, conversation, context) is not None
        )
    if conversation.source == ROOM_SOURCE:
        return False
    if conversation.source != INDEPENDENT_JOB_SOURCE:
        return True
    if run_id is None:
        return False
    from app.services.independent_job_runs import can_read_independent_child_run

    return await can_read_independent_child_run(
        db, conversation_id=conversation.id, run_id=run_id, context=context
    )


def conversation_read_predicate(
    conversation_id: UUID, context: OrgContext
) -> ColumnElement[bool] | None:
    """``load_private_conversation`` as a predicate, where it can be one.

    True exactly when that load returns an ordinary conversation of this scope. A
    published context has no such predicate (``None``), and a background child reads as
    false: both keep the full check, which looks at the live delegation.
    """
    if isinstance(context, PublishedConversationContext):
        return None
    if isinstance(context, RoomExecutionContext):
        return false()
    actor = PrivateResourceActor(context.user_id, context.org_id, context.tenant_id)
    return and_(
        private_actor_current_predicate(actor),
        select(Conversation.id)
        .where(
            Conversation.id == conversation_id,
            private_scope_predicate(Conversation, context),
            Conversation.source.not_in(
                DEDICATED_CHAT_SOURCES | {INDEPENDENT_JOB_SOURCE, ROOM_SOURCE}
            ),
        )
        .exists(),
    )


async def load_private_conversation(
    db: AsyncSession, conversation_id: UUID, context: OrgContext
) -> Conversation | None:
    await require_private_actor(db, context)
    row = await db.scalar(
        select(Conversation)
        .where(Conversation.id == conversation_id, execution_conversation_predicate(context))
        .execution_options(autoflush=False)
    )
    return await readable_conversation(db, row, context)


async def resolve_conversation_actor(
    db: AsyncSession, conversation_id: UUID, user_id: UUID
) -> OrgContext:
    """Rehydrate an authorized target's persisted scope, never the user's preference."""
    conversation = (
        await db.execute(
            select(Conversation.user_id, Conversation.org_id, Conversation.tenant_id)
            .where(
                Conversation.id == conversation_id,
                Conversation.user_id == user_id,
                Conversation.source != ROOM_SOURCE,
            )
            .execution_options(autoflush=False)
        )
    ).one_or_none()
    if conversation is None:
        raise conversation_not_found()
    return await resolve_private_actor(
        db,
        PrivateResourceActor(
            user_id=conversation[0],
            org_id=conversation[1],
            tenant_id=conversation[2],
        ),
    )


def require_conversation_agent_id(conversation: Conversation) -> UUID:
    """Preserved history stays readable; an agentless history cannot start a run."""
    if conversation.agent_id is None:
        raise agent_not_found()
    return conversation.agent_id


async def lock_private_conversation(
    db: AsyncSession, conversation_id: UUID, context: OrgContext, *, for_audit: bool = False
) -> Conversation:
    proof = live_proof(db)
    if proof is not None:
        if proof.scope != execution_scope(context):
            raise conversation_not_found()
        row = held_conversation(db, conversation_id, context=context)
        if row is not None:
            return row
        candidate = await db.scalar(
            select(Conversation.id)
            .where(Conversation.id == conversation_id, execution_conversation_predicate(context))
            .execution_options(autoflush=False)
        )
        if candidate is None:
            raise conversation_not_found()
        row = await extend_proof_conversation(db, proof, context, conversation_id)
        if row is None:
            raise conversation_not_found()
        return row
    if isinstance(context, RoomExecutionContext):
        from app.authz.organization_execution_gateway import acquire_execution_proof

        if context.conversation_id != conversation_id:
            raise conversation_not_found()
        await acquire_execution_proof(
            db, context, root_agent_id=context.agent_id, conversation_ids=(conversation_id,)
        )
        row = held_conversation(db, conversation_id, context=context)
    else:
        if for_audit:
            # Audit inserts reference these parents. Lock them in parent order
            # before taking the conversation lock, including for archive writes.
            for parent in (
                select(Tenant.id).where(Tenant.id == context.tenant_id),
                select(Organization.id).where(
                    Organization.id == context.org_id, Organization.tenant_id == context.tenant_id
                ),
                select(User.id).where(User.id == context.user_id),
            ):
                await db.execute(
                    parent.with_for_update(read=True, key_share=True).execution_options(
                        autoflush=False
                    )
                )
        await _require_current_actor(db, context)
        row = await db.scalar(
            select(Conversation)
            .where(Conversation.id == conversation_id, execution_conversation_predicate(context))
            .with_for_update(of=Conversation)
            .execution_options(populate_existing=True, autoflush=False)
        )
    if row is None:
        raise conversation_not_found()
    return row


async def require_private_conversation(
    db: AsyncSession, conversation_id: UUID, context: OrgContext
) -> Conversation:
    await _require_current_actor(db, context)
    row = await db.scalar(
        select(Conversation)
        .where(Conversation.id == conversation_id, execution_conversation_predicate(context))
        .execution_options(populate_existing=True, autoflush=False)
    )
    row = await readable_conversation(db, row, context)
    if row is None:
        raise conversation_not_found()
    return row


async def _require_current_actor(db: AsyncSession, context: OrgContext) -> None:
    try:
        await require_private_actor(db, context)
    except AppError:
        raise conversation_not_found() from None
