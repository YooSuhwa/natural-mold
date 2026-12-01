from __future__ import annotations

import uuid
from typing import Literal

from sqlalchemy.ext.asyncio import AsyncSession

from app.agent_runtime.conversation_checkpointer import conversation_checkpointer
from app.authz.conversation_scope import lock_private_conversation
from app.authz.org_context import OrgContext
from app.error_codes import conversation_not_found
from app.exceptions import ConflictError
from app.models.conversation import DEDICATED_CHAT_SOURCES, PRIVATE_CHAT_SOURCES, Conversation
from app.schemas.conversation import MessagesEnvelope
from app.schemas.conversation_run import ConversationRunHistoryResponse
from app.services import conversation_run_service, thread_branch_service
from app.services.chat.messages import list_messages_from_checkpointer


async def read_transcript(
    db: AsyncSession,
    *,
    conversation_id: uuid.UUID,
    context: OrgContext,
    conv: Conversation,
    user_id: uuid.UUID,
    view: Literal["owner", "export"],
) -> MessagesEnvelope:
    if conv.source in DEDICATED_CHAT_SOURCES:
        raise conversation_not_found()
    if view == "export":
        # Serialize the decision, branch selection and checkpoint read with admission.
        conv = await lock_private_conversation(db, conversation_id, context)
        if conv.source in PRIVATE_CHAT_SOURCES:
            raise conversation_not_found()
    readable_run_ids = await conversation_run_service.readable_conversation_run_ids(
        db, conv, context
    )
    active_run = await conversation_run_service.current_run_for_conversation(
        db,
        conversation_id=conversation_id,
        context=context,
        readable_run_ids=readable_run_ids,
    )
    if view == "export" and active_run is not None:
        raise ConflictError(
            "conversation_export_run_active", "Wait for the current turn to finish."
        )
    active_run_response = (
        ConversationRunHistoryResponse.model_validate(active_run)
        if active_run is not None
        else None
    )
    latest_run = await conversation_run_service.latest_run_for_conversation(
        db,
        conversation_id=conversation_id,
        context=context,
        readable_run_ids=readable_run_ids,
    )
    latest_run_response = (
        ConversationRunHistoryResponse.model_validate(latest_run)
        if latest_run is not None
        else None
    )

    from app.agent_runtime.checkpointer import get_checkpointer

    tree = None
    try:
        checkpointer = await conversation_checkpointer(
            str(conversation_id), context, db=db, saver=get_checkpointer
        )
        tree = await thread_branch_service.build_message_tree(
            checkpointer,
            str(conversation_id),
            active_checkpoint_id=conv.active_branch_checkpoint_id,
            include_refusal_records=view == "export",
        )
    except RuntimeError:
        tree = None

    messages = []
    if tree is not None or conv.agent_lifecycle_state == "purged":
        messages = await list_messages_from_checkpointer(
            db,
            conv,
            context=context,
            user_id=user_id,
            tree=tree,
            audience="viewer" if view == "export" else "owner",
        )

    total_cost = sum(
        (m.usage.estimated_cost or 0.0)
        for m in messages
        if m.usage and m.usage.estimated_cost is not None
    )

    export_title = None
    if view == "export":
        # An unfinished turn has no final policy decision. Run previews, exceptions
        # and metric payloads are independent copies outside the viewer projection.
        active_run_response = latest_run_response = None
        if (
            tree is not None
            and messages
            and not tree.refusal_records
            and not any(message.withhold_public_trace for message in messages)
        ):
            export_title = conv.title

    if tree is None:
        return MessagesEnvelope(
            export_title=export_title,
            conversation_source=conv.source,
            messages=messages,
            active_run=active_run_response,
            latest_run=latest_run_response,
            total_estimated_cost=total_cost,
        )

    active_tip: uuid.UUID | None = None
    if tree.active_tip_message_id:
        from app.agent_runtime.message_utils import parse_msg_id

        active_tip = parse_msg_id(tree.active_tip_message_id, conversation_id, 0)
    return MessagesEnvelope(
        export_title=export_title,
        conversation_source=conv.source,
        messages=messages,
        active_run=active_run_response,
        latest_run=latest_run_response,
        active_tip_message_id=active_tip,
        active_checkpoint_id=conv.active_branch_checkpoint_id or tree.active_checkpoint_id,
        total_estimated_cost=total_cost,
    )
