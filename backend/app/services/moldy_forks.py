"""Bind an edited or regenerated request to selections of the verified branch producer."""

from dataclasses import dataclass
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.authz.conversation_input_scope import owned_input_predicate
from app.authz.org_context import OrgContext
from app.authz.scoping import private_scope_predicate
from app.error_codes import conversation_not_found
from app.models.conversation import Conversation
from app.models.conversation_run import ConversationRun
from app.models.conversation_run_input import ConversationRunInput
from app.schemas.moldy import MainContext
from app.services.moldy_context import resolve_main_target, stale_context
from app.services.moldy_selections import recheck_receipt, require_preserved_choices


async def producer_run(
    db: AsyncSession, ctx: OrgContext, conv: Conversation, rid: UUID
) -> ConversationRun:
    run = await db.scalar(
        select(ConversationRun)
        .where(
            private_scope_predicate(ConversationRun, ctx),
            ConversationRun.conversation_id == conv.id,
            ConversationRun.agent_id == conv.agent_id,
            ConversationRun.run_source == "CHAT",
            ConversationRun.id == rid,
        )
        .execution_options(populate_existing=True)
    )
    if not run:
        raise conversation_not_found()
    return run


@dataclass(frozen=True, slots=True)
class ForkChoice:
    input_id: UUID
    origin: MainContext


def origin_of(run: ConversationRun) -> MainContext | None:
    value = (run.metadata_json or {}).get("moldy_fork_origin")
    return MainContext.model_validate(value) if value else None


async def inherited_choice(
    db: AsyncSession,
    ctx: OrgContext,
    conv: Conversation,
    main: MainContext,
    producer: str | None,
    preview: str | None,
) -> ForkChoice | None:
    await resolve_main_target(db, ctx, conv.id, main)
    if not producer:
        raise stale_context()
    try:
        rid = UUID(producer)
    except ValueError as exc:
        raise stale_context() from exc
    run = await producer_run(db, ctx, conv, rid)
    meta = run.metadata_json or {}
    choice = meta.get("moldy_selection_input")
    if not choice:
        return None
    if (
        run.source not in ("chat", "resume", "edit", "regenerate")
        or run.status != "completed"
        or (meta.get("moldy_fork_branch") or meta.get("moldy_platform_read"))
        != main.model_dump(mode="json")
        or meta.get("inbox_source")
    ):
        raise stale_context()
    row = await db.scalar(
        select(ConversationRunInput)
        .where(
            owned_input_predicate(ctx),
            ConversationRunInput.conversation_id == conv.id,
            ConversationRunInput.id == UUID(choice),
            ConversationRunInput.status == "claimed",
        )
        .execution_options(populate_existing=True)
    )
    if not row or (run.source == "chat" and row.run_id != rid):
        raise conversation_not_found()
    origin = origin_of(run) or main
    if not await recheck_receipt(db, ctx, conv.id, row.id, origin):
        raise stale_context()
    if preview is not None:
        await require_preserved_choices(db, ctx, row, preview, receipt=origin)
    return ForkChoice(row.id, origin)


async def recheck_fork(
    db: AsyncSession, ctx: OrgContext, conv: Conversation, main: MainContext, rid: UUID
) -> None:
    run = await producer_run(db, ctx, conv, rid)
    meta = run.metadata_json or {}
    if choice := meta.get("moldy_fork_input"):
        if run.source not in ("edit", "regenerate") or meta.get("moldy_selection_input") != choice:
            raise stale_context()
        if not await recheck_receipt(db, ctx, conv.id, UUID(choice), origin_of(run) or main):
            raise stale_context()
