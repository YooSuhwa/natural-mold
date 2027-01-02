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
from app.services.returned_turns import TeamCheck, shown_turns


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

    check = TeamCheck()
    turns = await shown_turns(db, context, conversation_id, check)
    denied = turns.denied
    tree = None
    try:
        checkpointer = await conversation_checkpointer(
            str(conversation_id),
            context,
            db=db,
            saver=get_checkpointer,
            without=None if view == "export" else turns.unshown,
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

    if denied:
        from app.services.ag_ui_snapshot import load_ag_ui_snapshot

        if view == "export":
            raise conversation_not_found()
        visible = await load_ag_ui_snapshot(db, conv, context, include_display=True)
        if visible.display is None:
            raise conversation_not_found()
        allowed = {item.id for item in visible.display.messages}
        messages = [m for m in messages if m.id in allowed]
        for m in messages:
            if m.parent_id not in allowed:
                m.parent_id = None
            m.siblings = []
            m.sibling_checkpoint_ids = []
            m.branch_index = m.branch_total = None
        if active_run_response and active_run_response.id in denied:
            active_run_response = None
        if latest_run_response and latest_run_response.id in denied:
            latest_run_response = None
    total_cost = sum(
        (m.usage.estimated_cost or 0.0)
        for m in messages
        if m.usage and m.usage.estimated_cost is not None
    )

    export_title = None
    if view == "export":
        active_run_response = latest_run_response = None
        if (
            tree is not None
            and messages
            and not tree.refusal_records
            and not any(message.withhold_public_trace for message in messages)
        ):
            export_title = conv.title

    active_tip: uuid.UUID | None = None
    if tree is not None and tree.active_tip_message_id:
        from app.agent_runtime.message_utils import parse_msg_id

        active_tip = parse_msg_id(tree.active_tip_message_id, conversation_id, 0)
    result = MessagesEnvelope(
        export_title=export_title,
        conversation_source=conv.source,
        messages=messages,
        active_run=active_run_response,
        latest_run=latest_run_response,
        active_tip_message_id=active_tip,
        active_checkpoint_id=(conv.active_branch_checkpoint_id or tree.active_checkpoint_id)
        if tree is not None
        else None,
        total_estimated_cost=total_cost,
    )
    if latest_run is not None and latest_run.status != "completed":
        result.withhold_unfinished_output()
    if denied:
        if result.active_tip_message_id not in allowed:
            result.active_tip_message_id = None
        result.active_checkpoint_id = None
    if turns != await shown_turns(db, context, conversation_id, check):
        raise conversation_not_found()
    return result
