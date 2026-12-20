from __future__ import annotations

import uuid
from dataclasses import dataclass

from fastapi import HTTPException, Request
from pydantic import ValidationError
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.authz.conversation_input_scope import owned_input_predicate
from app.authz.conversation_scope import require_private_conversation
from app.authz.conversation_steer_scope import steer_owned_by
from app.authz.execution_lock_cursor import LockClass
from app.authz.org_context import OrgContext
from app.authz.organization_execution_gateway import lock_query
from app.conversation_gate.decisions import record_admitted_action
from app.conversation_gate.ingress import Admitted
from app.dependencies import CurrentUser
from app.guardrails.detectors import mask_secret_spans
from app.guardrails.pinning import queue_admission_policy
from app.models.conversation_run import ConversationRun
from app.models.conversation_run_input import ConversationRunInput
from app.schemas.chat_resource_context import INTERNAL_RESOURCE_CONTEXT_KEY
from app.schemas.moldy import MainContext
from app.services import conversation_run_service
from app.services.ag_ui_queue_edit import QueueTextMessage
from app.services.chat_resource_context_payload import frozen_resource_context_from_payload
from app.services.conversation_audit_service import record_conversation_run_audit
from app.services.conversation_run_queue_mutations import (
    lock_owned_conversation,
    queue_input_not_found,
    require_queue_executable,
    require_unprotected_input,
)
from app.services.conversation_run_queue_payload import refused_payload
from app.services.queue_result_access import hidden_results, queued_skills_readable, result_origins
from app.services.steer_inputs import SteerExtras
from app.services.tool_connection_wait_queue import is_held, require_not_waiting

_INTERRUPT_PRIORITY = 100


@dataclass(frozen=True, slots=True)
class PromotedConversationInput:
    input: ConversationRunInput
    predecessor_run_id: uuid.UUID | None
    replayed: bool = False


def _conflict(message: str) -> HTTPException:
    return HTTPException(status_code=409, detail=message)


async def interrupt_active_for_input(
    db: AsyncSession,
    *,
    conversation_id: uuid.UUID,
    context: OrgContext,
    user: CurrentUser,
    request: Request,
    admitted: Admitted | None = None,
) -> ConversationRun | None:
    """Request cancellation of the predecessor within the new input's transaction."""
    active = await conversation_run_service.get_active_run(
        db, conversation_id=conversation_id, context=context
    )
    if active is None:
        return None
    active = await conversation_run_service.get_run_for_user(
        db, conversation_id=conversation_id, run_id=active.id, context=context, for_update=True
    )
    if active is not None:
        await conversation_run_service.request_cancel_run(db, active, reason="steer")
        if admitted is not None:
            await record_admitted_action(
                db, admitted, "conversation.run_steer_request", run_id=active.id
            )
        else:
            await record_conversation_run_audit(
                db,
                action="conversation.run_steer_request",
                run=active,
                user=user,
                request=request,
                status="canceling",
            )
    return active


async def apply_pending_input(
    db: AsyncSession,
    *,
    conversation_id: uuid.UUID,
    input_id: uuid.UUID,
    context: OrgContext,
    expected_revision: int,
    run_id: uuid.UUID,
    action_id: uuid.UUID | None = None,
    main: MainContext | None = None,
) -> ConversationRunInput:
    """Transfer an ordinary queue item to the selected run in its admission transaction."""
    from app.conversation_gate.web_changes import Change, Replay, prepare_change, save_receipt
    from app.conversation_runs.inbox import UserSteer, admit_inbox_post, post_to_inbox
    from app.models.conversation_run_steer import ConversationRunSteer
    from app.services.conversation_run_steers import lock_steer_conversation

    checked = None
    if not action_id:
        from app.services.moldy_context import require_ordinary_change

        await require_ordinary_change(db, context, conversation_id, main)
    if action_id:
        change = Change(
            "apply", conversation_id, action_id, input_id, expected_revision, run_id, main=main
        )
        checked = await prepare_change(db, context, change)
        if isinstance(checked, Replay):
            if not checked.row:
                raise queue_input_not_found()
            return checked.row
    agent_id = await lock_steer_conversation(db, conversation_id, context)
    queued = await db.scalar(
        select(ConversationRunInput)
        .where(
            ConversationRunInput.conversation_id == conversation_id,
            ConversationRunInput.id == input_id,
            ConversationRunInput.agent_id == agent_id,
            owned_input_predicate(context),
        )
        .execution_options(populate_existing=True)
    )
    if queued is None or await hidden_results(db, context, result_origins([queued])):
        raise queue_input_not_found()
    from app.services.moldy_selections import selected

    await selected(db, context, queued.conversation_id, queued.id, replace=True)
    await require_not_waiting(db, queued.id)
    request_id = uuid.uuid5(input_id, f"apply:{expected_revision}:{run_id}")
    if queued.status == "canceled" and queued.revision == expected_revision + 1:
        transferred = await db.scalar(
            select(ConversationRunSteer.id).where(
                ConversationRunSteer.conversation_id == conversation_id,
                ConversationRunSteer.client_request_id == request_id,
                steer_owned_by(context.user_id),
            )
        )
        if transferred is not None:
            return queued
    if queued.status != "pending" or queued.revision != expected_revision:
        raise _conflict("The queued input has changed")
    if not checked:
        await require_unprotected_input(db, queued, context)
    messages = queued.input_payload.get("messages")
    if (
        queued.source != "chat"
        or queued.priority >= _INTERRUPT_PRIORITY
        or queued.checkpoint_id is not None
        or queued.input_payload.keys() - {"messages", INTERNAL_RESOURCE_CONTEXT_KEY}
        or not isinstance(messages, list)
        or len(messages) != 1
    ):
        raise _conflict("Only an ordinary chat input can be applied to a running conversation")
    try:
        text = QueueTextMessage.model_validate(messages[0]).text
    except ValidationError as exc:
        raise _conflict(
            "Only an ordinary chat input can be applied to a running conversation"
        ) from exc
    frozen = frozen_resource_context_from_payload(queued.input_payload)
    queued_extras = (
        SteerExtras(
            queued.attachment_ids,
            queued.image_description_admission,
            frozen.model_dump(mode="json") if frozen is not None else None,
        )
        if queued.attachment_ids or frozen is not None
        else None
    )
    if checked and checked.steer:
        result = await post_to_inbox(
            db,
            checked.steer,
            admitted=checked.proof,
            policy_version=checked.proof.policy_version,
            checked_change=checked,
        )
    else:
        await admit_inbox_post(
            db,
            UserSteer(
                conversation_id=conversation_id,
                run_id=run_id,
                context=context,
                client_request_id=request_id,
                text=text,
                check_current_policy=True,
                queued_extras=queued_extras,
            ),
        )
    if mask_secret_spans(text) != text:
        queued.input_payload = refused_payload(queued.id, queued.input_payload)
    from app.services.execution_contract.chat import close_input

    await close_input(db, queued, context, "superseded")
    queued.status = "canceled"
    queued.revision += 1
    if checked:
        save_receipt(db, context, checked, row=queued, steer=result.given)
    await db.flush()
    return queued


async def promote_pending_input(
    db: AsyncSession,
    *,
    conversation_id: uuid.UUID,
    input_id: uuid.UUID,
    context: OrgContext,
    expected_revision: int,
    action_id: uuid.UUID | None = None,
    main: MainContext | None = None,
    expected_predecessor_run_id: uuid.UUID | None = None,
) -> PromotedConversationInput:
    """Promote one pending input and persist predecessor cancellation in one transaction."""
    from app.conversation_gate.decisions import GateReason, GateRejected
    from app.conversation_gate.web_changes import Change, Replay, prepare_change, save_receipt

    checked = None
    if not action_id:
        from app.services.moldy_context import require_ordinary_change

        await require_ordinary_change(db, context, conversation_id, main)
    if action_id:
        change = Change(
            "promote",
            conversation_id,
            action_id,
            input_id,
            expected_revision,
            expected_predecessor_run_id,
            main=main,
        )
        checked = await prepare_change(db, context, change)
        if isinstance(checked, Replay):
            if not checked.row:
                raise queue_input_not_found()
            return PromotedConversationInput(checked.row, None, True)
    await require_queue_executable(db, conversation_id, context)
    conversation = await lock_owned_conversation(
        db,
        conversation_id=conversation_id,
        context=context,
    )
    if conversation.queue_paused:
        raise _conflict("Resume the conversation queue before steering")

    active = await conversation_run_service.get_active_run(
        db,
        conversation_id=conversation_id,
        context=context,
    )
    if active is not None:
        active = await conversation_run_service.get_run_for_user(
            db,
            conversation_id=conversation_id,
            run_id=active.id,
            context=context,
            for_update=True,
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
    await require_not_waiting(db, queued.id)
    if queued.source == "goal_followup":
        raise _conflict("A goal followup cannot interrupt a user input")
    if queued.status != "pending":
        raise _conflict("Only pending conversation inputs can be promoted")
    if queued.revision != expected_revision:
        raise _conflict("Conversation input revision is stale")
    if queued.checkpoint_id is not None:
        raise _conflict("Queued edit and regenerate requests cannot be promoted")
    if queued.priority >= _INTERRUPT_PRIORITY:
        raise _conflict("Conversation input is already promoted")

    interrupted = await conversation_run_service.get_latest_interrupted_run(
        db,
        conversation_id=conversation_id,
        context=context,
    )
    if interrupted is not None:
        raise _conflict("Resolve the pending approval before steering")

    if action_id and (active.id if active else None) != expected_predecessor_run_id:
        raise _conflict("The preceding run has changed")
    if active is not None:
        policy = await queue_admission_policy(
            db, queued, context, conversation_source=conversation.source
        )
        if policy and not checked:
            raise GateRejected(GateReason.UNSUPPORTED_FIELD)
    from app.services.moldy_selections import selected

    if main:
        await selected(db, context, conversation_id, queued.id)
    if checked:
        checked.verify(context, change, queued.input_payload)
    if queued.source == "chat" and (
        frozen := frozen_resource_context_from_payload(queued.input_payload)
    ):
        if not await queued_skills_readable(db, context, conversation_id, frozen):
            raise queue_input_not_found()
        for resource in frozen.resources:
            if resource.kind == "conversation":
                await require_private_conversation(db, resource.id, context)
    queued.priority = _INTERRUPT_PRIORITY
    queued.revision += 1
    if checked:
        save_receipt(db, context, checked, row=queued)
    await db.flush()
    if active is not None and await is_held(db, queued.id):
        active = None
    if active is not None:
        await conversation_run_service.request_cancel_run(db, active, reason="steer")
    await db.flush()
    return PromotedConversationInput(
        input=queued,
        predecessor_run_id=active.id if active is not None else None,
    )
