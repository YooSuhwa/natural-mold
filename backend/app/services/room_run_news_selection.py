"""Bind the reviewed connection of a physical Room run before its graph may start."""

from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import lazyload, load_only

from app.agent_runtime.room_news_connection import bind_run_news, run_news_selection
from app.agent_runtime.room_resource_connections import RoomToolConnection
from app.authz.room_execution_context import RoomExecutionContext
from app.authz.scoping import private_scope_predicate
from app.conversation_gate.decisions import GateReason, GateRejected
from app.models.conversation_run import ConversationRun
from app.models.room_work_execution import RoomAssignmentRun


async def bind_configured_room_news(
    db: AsyncSession,
    run: ConversationRun,
    context: RoomExecutionContext,
    selection: tuple[UUID, UUID] | None,
    *,
    recovering: bool = False,
) -> None:
    if run.id != context.run_id:
        raise GateRejected(GateReason.INVALID_ADMISSION)
    if recovering and run_news_selection(run) != selection:
        raise GateRejected(GateReason.INVALID_ADMISSION)
    if run.source == "resume":
        # A continuation must use the original connection, including the absence of one.
        # Checking only the child's metadata would allow a new personal binding on resume.
        parent = await db.scalar(
            select(ConversationRun)
            .join(RoomAssignmentRun, RoomAssignmentRun.run_id == ConversationRun.id)
            .options(lazyload("*"), load_only(ConversationRun.metadata_json))
            .where(
                ConversationRun.id == run.parent_run_id,
                ConversationRun.status == "interrupted",
                ConversationRun.conversation_id == context.conversation_id,
                ConversationRun.agent_id == context.agent_id,
                private_scope_predicate(ConversationRun, context),
                RoomAssignmentRun.binding_id == context.binding_id,
                RoomAssignmentRun.assignment_id == context.assignment_id,
                RoomAssignmentRun.conversation_id == context.conversation_id,
            )
        )
        if parent is None or run_news_selection(parent) != selection:
            raise GateRejected(GateReason.INVALID_ADMISSION)
    bind_run_news(run, selection)


async def recheck_locked_news(
    db: AsyncSession, context: RoomExecutionContext, tools: tuple[RoomToolConnection, ...]
) -> None:
    """Recheck the physical run's selected connection under the Room execution locks."""
    for tool in tools:
        if tool.news_policy_digest is None:
            continue
        from app.agent_runtime.room_news_access import (
            RoomNewsSelection,
            require_locked_room_news_selection,
        )

        if tool.credential_id is None:
            raise GateRejected(GateReason.INVALID_ADMISSION)
        await require_locked_room_news_selection(
            db,
            context,
            RoomNewsSelection(tool.resource_id, tool.credential_id),
            policy_digest=tool.news_policy_digest,
        )
