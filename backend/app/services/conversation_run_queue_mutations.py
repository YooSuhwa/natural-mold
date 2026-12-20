from __future__ import annotations

import uuid

from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.authz.conversation_input_scope import lineage_input_predicate, owned_input_predicate
from app.authz.conversation_scope import lock_private_conversation
from app.authz.execution_lock_cursor import LockClass
from app.authz.org_context import OrgContext
from app.authz.organization_execution_gateway import lock_many, lock_query
from app.authz.room_execution_context import RoomExecutionContext
from app.conversation_gate.decisions import GateReason, GateRejected
from app.conversation_runs.commands import COMMAND_SOURCES
from app.conversation_runs.sources import AGENT_SOURCES
from app.exceptions import AppError
from app.guardrails.pinning import queue_admission_policy
from app.models.conversation import Conversation
from app.models.conversation_run import utc_now_naive
from app.models.conversation_run_input import ConversationRunInput
from app.schemas.moldy import MainContext
from app.services.chat.conversations import require_executable_conversation
from app.services.chat_resource_context_sources import ResourceContextScope
from app.services.conversation_run_queue_payload import JsonValue, validate_queue_input_payload
from app.services.queue_result_access import hidden_results, result_origins
from app.services.tool_connection_wait_queue import cancel_input_waits, retry_basis_position


def queue_input_not_found() -> HTTPException:
    return HTTPException(status_code=404, detail="Conversation input not found")


def _conflict(message: str) -> HTTPException:
    return HTTPException(status_code=409, detail=message)


async def require_unprotected_input(
    db: AsyncSession, queued: ConversationRunInput, context: OrgContext
) -> None:
    """Check both the original admission and today's policy before a new unchecked write."""
    conversation = await lock_owned_conversation(
        db, conversation_id=queued.conversation_id, context=context
    )
    if conversation.agent_id != queued.agent_id:
        raise queue_input_not_found()
    policy = await queue_admission_policy(
        db, queued, context, conversation_source=conversation.source
    )
    if policy is not None:
        raise GateRejected(GateReason.UNSUPPORTED_FIELD)


async def require_queue_executable(
    db: AsyncSession, conversation_id: uuid.UUID, context: OrgContext
) -> uuid.UUID:
    try:
        return await require_executable_conversation(db, conversation_id, context)
    except AppError as exc:
        if isinstance(context, RoomExecutionContext) or exc.code == "AGENT_ARCHIVED":
            raise
        raise queue_input_not_found() from exc


async def lock_owned_conversation(
    db: AsyncSession,
    *,
    conversation_id: uuid.UUID,
    context: OrgContext,
) -> Conversation:
    try:
        return await lock_private_conversation(db, conversation_id, context)
    except AppError as exc:
        if exc.status != 404:
            raise
        raise queue_input_not_found() from exc


async def list_inputs(
    db: AsyncSession,
    *,
    conversation_id: uuid.UUID,
    context: OrgContext,
    input_id: uuid.UUID | None = None,
) -> list[ConversationRunInput]:
    from app.services.conversation_run_service import readable_conversation_run_ids

    conversation = await lock_owned_conversation(
        db,
        conversation_id=conversation_id,
        context=context,
    )
    query = (
        select(ConversationRunInput)
        .where(
            ConversationRunInput.conversation_id == conversation_id,
            owned_input_predicate(context),
            ConversationRunInput.source.notin_(COMMAND_SOURCES),
        )
        .order_by(
            ConversationRunInput.priority.desc(),
            ConversationRunInput.position,
            ConversationRunInput.created_at,
        )
    )
    if input_id is not None:
        query = query.where(ConversationRunInput.id == input_id)
    run_ids = await readable_conversation_run_ids(db, conversation, context)
    if run_ids is not None:
        query = query.where(lineage_input_predicate(conversation, run_ids))
    return list(await db.scalars(query))


async def _pending_input_for_update(
    db: AsyncSession,
    *,
    conversation_id: uuid.UUID,
    input_id: uuid.UUID,
    context: OrgContext,
    expected_revision: int,
) -> ConversationRunInput:
    await require_queue_executable(db, conversation_id, context)
    await lock_owned_conversation(
        db,
        conversation_id=conversation_id,
        context=context,
    )
    queued = await lock_query(
        db,
        LockClass.INPUT,
        select(ConversationRunInput)
        .where(
            ConversationRunInput.id == input_id,
            ConversationRunInput.conversation_id == conversation_id,
            owned_input_predicate(context),
        )
        .with_for_update(),
    )
    if queued is None or await hidden_results(db, context, result_origins([queued])):
        raise queue_input_not_found()
    if queued.source == "goal_followup":
        raise _conflict("Change the goal to update its automatic followup")
    if queued.status != "pending":
        raise _conflict("Only pending conversation inputs can be changed")
    if queued.revision != expected_revision:
        raise _conflict("Conversation input revision is stale")
    return queued


async def edit_pending_input(
    db: AsyncSession,
    *,
    conversation_id: uuid.UUID,
    input_id: uuid.UUID,
    context: OrgContext,
    expected_revision: int,
    input_payload: dict[str, JsonValue],
    action_id: uuid.UUID | None = None,
    main: MainContext | None = None,
) -> ConversationRunInput:
    from app.conversation_gate.web_changes import Change, Replay, prepare_change, save_receipt

    checked = None
    if not action_id:
        from app.services.moldy_context import require_ordinary_change

        await require_ordinary_change(db, context, conversation_id, main)
    if action_id:
        change = Change(
            "queue_edit", conversation_id, action_id, input_id, expected_revision, main=main
        )
        checked = await prepare_change(db, context, change, payload=input_payload)
        if isinstance(checked, Replay):
            if not checked.row:
                raise queue_input_not_found()
            return checked.row
        if checked:
            input_payload = checked.payload
    input_payload = validate_queue_input_payload(input_payload)
    if "attachments" in input_payload:
        raise _conflict("Queued attachments cannot be changed through input edit")
    queued = await _pending_input_for_update(
        db,
        conversation_id=conversation_id,
        input_id=input_id,
        context=context,
        expected_revision=expected_revision,
    )
    if queued.source in AGENT_SOURCES:
        raise _conflict("Input sent by an agent cannot be edited")
    from app.services.ag_ui_queue_edit import public_queue_edit
    from app.services.chat_resource_context_integration import freeze_resource_context_payload

    if queued.agent_id is None:
        raise queue_input_not_found()
    if not checked:
        await require_unprotected_input(db, queued, context)
    public = await public_queue_edit(db, context, queued, input_payload)
    frozen = await freeze_resource_context_payload(
        db,
        ResourceContextScope(
            context=context, agent_id=queued.agent_id, conversation_id=conversation_id
        ),
        public,
    )
    from app.services.execution_contract.chat import enqueue

    validated = validate_queue_input_payload(frozen)
    if checked:
        checked.verify(context, change, validated)
    queued.input_payload = validated
    queued.revision += 1
    if checked:
        save_receipt(db, context, checked, row=queued)
    await db.flush()
    await enqueue(db, queued, context, edit=True)
    return queued


async def delete_pending_input(
    db: AsyncSession,
    *,
    conversation_id: uuid.UUID,
    input_id: uuid.UUID,
    context: OrgContext,
    expected_revision: int,
) -> ConversationRunInput:
    queued = await _pending_input_for_update(
        db,
        conversation_id=conversation_id,
        input_id=input_id,
        context=context,
        expected_revision=expected_revision,
    )
    queued.status = "canceled"
    queued.revision += 1
    from app.services.execution_contract.chat import close_input

    await close_input(db, queued, context, "canceled")
    await cancel_input_waits(db, queued.id)
    await db.flush()
    return queued


async def reorder_pending_inputs(
    db: AsyncSession,
    *,
    conversation_id: uuid.UUID,
    context: OrgContext,
    ordered_input_ids: list[uuid.UUID],
    expected_revisions: dict[uuid.UUID, int],
) -> list[ConversationRunInput]:
    await require_queue_executable(db, conversation_id, context)
    await lock_owned_conversation(
        db,
        conversation_id=conversation_id,
        context=context,
    )
    pending = await lock_many(
        db,
        LockClass.INPUT,
        select(ConversationRunInput)
        .where(
            ConversationRunInput.conversation_id == conversation_id,
            owned_input_predicate(context),
            ConversationRunInput.status == "pending",
        )
        .with_for_update(),
    )
    denied = await hidden_results(db, context, result_origins(pending))
    by_id = {item.id: item for item in pending if item.id not in denied}
    if len(ordered_input_ids) != len(set(ordered_input_ids)) or set(ordered_input_ids) != set(
        by_id
    ):
        raise _conflict("Reorder must include every pending conversation input exactly once")
    after = await retry_basis_position(db, conversation_id)
    for position, input_id in enumerate(ordered_input_ids, start=(after or 0) + 1):
        item = by_id[input_id]
        if expected_revisions.get(input_id) != item.revision:
            raise _conflict("Conversation input revision is stale")
        item.position = position
        item.revision += 1
    await db.flush()
    return [by_id[input_id] for input_id in ordered_input_ids]


async def pause_queue(
    db: AsyncSession,
    *,
    conversation_id: uuid.UUID,
    context: OrgContext,
) -> Conversation:
    await require_queue_executable(db, conversation_id, context)
    conversation = await lock_owned_conversation(
        db,
        conversation_id=conversation_id,
        context=context,
    )
    conversation.queue_paused = True
    conversation.queue_paused_at = conversation.queue_paused_at or utc_now_naive()
    await db.flush()
    return conversation


async def resume_queue(
    db: AsyncSession,
    *,
    conversation_id: uuid.UUID,
    context: OrgContext,
) -> Conversation:
    await require_queue_executable(db, conversation_id, context)
    conversation = await lock_owned_conversation(
        db,
        conversation_id=conversation_id,
        context=context,
    )
    conversation.queue_paused = False
    conversation.queue_paused_at = None
    await db.flush()
    return conversation


__all__ = [
    "delete_pending_input",
    "edit_pending_input",
    "list_inputs",
    "lock_owned_conversation",
    "pause_queue",
    "queue_input_not_found",
    "require_queue_executable",
    "require_unprotected_input",
    "reorder_pending_inputs",
    "resume_queue",
]
