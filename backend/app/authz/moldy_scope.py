from uuid import UUID

from sqlalchemy import ColumnElement, and_, select, true
from sqlalchemy.ext.asyncio import AsyncSession

from app.authz.org_context import OrgContext
from app.authz.scoping import private_scope_predicate
from app.feature_settings import MOLDY_MAIN, effective_setting
from app.models.agent import Agent
from app.models.conversation import Conversation
from app.models.moldy import MoldyContext, MoldyProfile, MoldyRequest


def unmanaged_agent(alias: type[Agent] = Agent) -> ColumnElement[bool]:
    """Use the visible agent itself even when an administrator cannot read owner profiles."""
    return alias.is_moldy_managed.is_(False)


async def has_managed_chat(
    db: AsyncSession,
    ctx: OrgContext,
    agent_id: UUID,
    conversation_id: UUID | None = None,
    *,
    receipt_id: str | None = None,
) -> bool:
    """A temporary tab never authorizes a normal chat with its underlying profile."""
    if (await effective_setting(db, MOLDY_MAIN, ctx)).value is not True:
        return False
    separate = (
        select(MoldyRequest.id)
        .where(
            private_scope_predicate(MoldyRequest, ctx),
            MoldyRequest.operation == "session",
            MoldyRequest.main_generation.is_(None),
            MoldyRequest.target_id == Conversation.id,
        )
        .exists()
    )
    query = (
        select(MoldyContext.main_generation, MoldyProfile.main_generation, MoldyContext.active)
        .select_from(Conversation)
        .join(MoldyProfile, MoldyProfile.agent_id == Conversation.agent_id)
        .outerjoin(
            MoldyContext,
            and_(
                private_scope_predicate(MoldyContext, ctx),
                MoldyContext.profile_id == MoldyProfile.id,
                MoldyContext.purpose == "main",
                MoldyContext.execution_conversation_id == Conversation.id,
                MoldyContext.main_conversation_id == MoldyProfile.main_conversation_id,
                MoldyContext.active.is_(True) if receipt_id is None else true(),
            ),
        )
        .where(
            private_scope_predicate(MoldyProfile, ctx),
            private_scope_predicate(Conversation, ctx),
            MoldyProfile.provision_state == "ready",
            Conversation.agent_id == agent_id,
            Conversation.source.in_(("ui", "draft")),
            MoldyContext.id.is_not(None) | separate,
        )
    )
    if conversation_id is not None:
        query = query.where(Conversation.id == conversation_id)
    else:
        query = query.where(
            MoldyContext.id.is_(None)
            | (MoldyContext.main_generation == MoldyProfile.main_generation)
        )
    row = (await db.execute(query.limit(1))).one_or_none()
    if row is None:
        return False
    generation, current, active = row
    if generation is not None and generation != current:
        from app.services.moldy_context import stale_context

        raise stale_context()
    if active is False:
        from app.authz.moldy_tasks import continued_execution
        from app.models.ag_ui_command_receipt import AgUiCommandReceipt as Receipt
        from app.services.moldy_context import stale_context

        if conversation_id is None or receipt_id is None:
            return False
        if not await continued_execution(db, ctx, conversation_id):
            return False
        stored = await db.scalar(
            select(Receipt.public_run_id)
            .where(
                private_scope_predicate(Receipt, ctx),
                Receipt.conversation_id == conversation_id,
                Receipt.public_run_id == receipt_id,
            )
            .with_for_update(read=True)
        )
        if stored is None:
            raise stale_context()
    return True
