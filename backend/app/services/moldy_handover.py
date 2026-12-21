"""Keep the stable main while retiring a finished execution under its original lock."""

from uuid import UUID

from sqlalchemy import or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.authz.org_context import OrgContext
from app.authz.scoping import private_scope_predicate
from app.conversation_gate.policy import read_private_text_policy
from app.models.conversation import Conversation
from app.models.conversation_run import ConversationRun
from app.models.conversation_run_input import ConversationRunInput
from app.models.moldy import MoldyContext, MoldyProfile, MoldyRequest
from app.schemas.moldy import MainContext, PreviousExecution
from app.services.moldy_context import resolve_main_target, stale_context


def pressure(ctx: OrgContext, cid: UUID):
    return select(MoldyRequest.id).where(
        private_scope_predicate(MoldyRequest, ctx),
        MoldyRequest.operation == "context.pressure",
        MoldyRequest.request_id == cid,
    )


async def mark_pressure(
    db: AsyncSession, ctx: OrgContext, run: ConversationRun, main: MainContext
) -> None:
    from app.services.ag_ui_request_digest import ag_ui_request_digest
    from app.services.moldy_sessions import owner

    if not await db.scalar(pressure(ctx, run.conversation_id)):
        db.add(
            MoldyRequest(
                **owner(ctx),
                operation="context.pressure",
                request_id=run.conversation_id,
                request_hash=ag_ui_request_digest(main.model_dump(mode="json")),
                main_generation=main.main_generation,
                target_id=main.main_conversation_id,
                execution_request_id=run.id,
            )
        )
        await db.flush()


async def required(db: AsyncSession, ctx: OrgContext, cid: UUID) -> bool:
    from app.services.conversation_run_service import unresolved_interrupt

    runs = select(ConversationRun.id).where(
        ConversationRun.conversation_id == cid, private_scope_predicate(ConversationRun, ctx)
    )
    if await db.scalar(
        runs.where(
            or_(
                ConversationRun.is_active.is_(True),
                ConversationRun.status.in_(("running", "queued", "canceling")),
                unresolved_interrupt(None),
            )
        ).limit(1)
    ):
        return False
    if await db.scalar(
        select(ConversationRunInput.id)
        .where(
            ConversationRunInput.conversation_id == cid, ConversationRunInput.status == "pending"
        )
        .limit(1)
    ):
        return False
    if await db.scalar(pressure(ctx, cid)):
        return True
    prior = await db.scalar(
        select(ConversationRun.metadata_json["moldy_context_policy"].as_string())
        .where(
            private_scope_predicate(ConversationRun, ctx),
            ConversationRun.conversation_id == cid,
            ConversationRun.source.in_(("chat", "resume")),
            ConversationRun.run_source == "CHAT",
            ConversationRun.metadata_json["moldy_context_policy"].as_string().is_not(None),
            ConversationRun.status == "completed",
        )
        .order_by(ConversationRun.created_at.desc(), ConversationRun.id.desc())
        .limit(1)
    )
    if not prior:
        return False
    from app.conversation_gate.decisions import GateRejected

    try:
        current = await read_private_text_policy(db, ctx.tenant_id)
    except GateRejected:
        return False
    return prior != current.version


async def advance(
    db: AsyncSession, ctx: OrgContext, profile: MoldyProfile, previous: PreviousExecution
) -> UUID:
    from app.services.chat.chat_execution_preparation import create_conversation
    from app.services.moldy_sessions import owner

    cid = previous.conversation_id
    if previous.main.main_conversation_id != profile.main_conversation_id:
        raise stale_context()
    target = await resolve_main_target(db, ctx, cid, previous.main, lock=True)
    if not target or not await required(db, ctx, cid):
        raise stale_context()
    conv = await db.get_one(Conversation, cid)
    if conv.source != "ui":
        raise stale_context()
    successor = await create_conversation(db, profile.agent_id, context=ctx, source="ui")
    from app.services.moldy_access import revoke_all

    await revoke_all(db, ctx, profile)
    target.active = False
    target.checkpoint_id = conv.active_branch_checkpoint_id
    await db.flush()
    db.add(
        MoldyContext(
            **owner(ctx),
            profile_id=profile.id,
            main_conversation_id=target.main_conversation_id,
            main_generation=target.main_generation,
            execution_conversation_id=successor.id,
            context_revision=target.context_revision + 1,
        )
    )
    profile.revision += 1
    await db.flush()
    return successor.id
