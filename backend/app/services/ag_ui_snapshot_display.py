"""Load chat presentation metadata using the snapshot's already selected history."""

from collections.abc import Sequence
from datetime import datetime, timedelta
from typing import Any

from langchain_core.messages import BaseMessage
from pydantic import ValidationError
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.agent_runtime.assistant.edit_transaction import ASSISTANT_EDIT_RESULT
from app.agent_runtime.message_utils import extract_usage_breakdown, parse_msg_id
from app.authz.message_feedback_scope import owned_feedback_predicate
from app.authz.org_context import OrgContext
from app.models.conversation import ASSISTANT_EDIT_SOURCE, Conversation
from app.models.conversation_run import ConversationRun
from app.models.message_feedback import MessageFeedback
from app.schemas.assistant import AssistantEditResult
from app.schemas.conversation import MessageFeedbackBrief, MessageResponse, MessagesEnvelope
from app.schemas.conversation_run import ConversationRunHistoryResponse
from app.services import conversation_run_service
from app.services.ag_ui_snapshot_history import SnapshotHistory, SnapshotMessageRef
from app.services.artifact_service import list_conversation_artifacts_by_message_id
from app.services.chat.usage import _resolve_agent_model_pricing, restore_settled_costs


def _assistant_result(
    conversation: Conversation, latest: ConversationRun | None
) -> AssistantEditResult | None:
    if conversation.source != ASSISTANT_EDIT_SOURCE or latest is None:
        return None
    raw = (latest.metadata_json or {}).get(ASSISTANT_EDIT_RESULT)
    if raw is None:
        return None
    try:
        result = AssistantEditResult.model_validate(raw)
    except ValidationError:
        return None
    return result if result.agent_id == conversation.assistant_target_id else None


async def load_snapshot_display(
    db: AsyncSession,
    conversation: Conversation,
    context: OrgContext,
    history: SnapshotHistory,
    entries: Sequence[tuple[SnapshotMessageRef, dict[str, Any]]],
) -> MessagesEnvelope | None:
    """Use the existing message UUIDs and branch; load only metadata used by the chat."""
    if history.source == "retained" or (history.source == "legacy" and entries):
        return None
    readable = await conversation_run_service.readable_conversation_run_ids(
        db, conversation, context
    )
    active = await conversation_run_service.current_run_for_conversation(
        db,
        conversation_id=conversation.id,
        context=context,
        readable_run_ids=readable,
    )
    latest = await conversation_run_service.latest_run_for_conversation(
        db,
        conversation_id=conversation.id,
        context=context,
        readable_run_ids=readable,
    )
    rows: list[MessageResponse] = []
    if entries:
        cost_in, cost_out = await _resolve_agent_model_pricing(db, conversation)
        feedback = dict(
            (
                await db.execute(
                    select(MessageFeedback.message_id, MessageFeedback.rating).where(
                        owned_feedback_predicate(conversation.id, context.user_id),
                    )
                )
            )
            .tuples()
            .all()
        )
        artifacts = await list_conversation_artifacts_by_message_id(
            db,
            context=context,
            conversation_id=conversation.id,
        )
        for ref, public in entries:
            message = ref.message
            if public["role"] not in ("user", "assistant") or not isinstance(message, BaseMessage):
                continue
            mid = parse_msg_id(message.id, conversation.id, ref.original_index)
            stamp = (conversation.message_timestamps or {}).get(str(mid))
            rating = feedback.get(str(mid))
            rows.append(
                MessageResponse(
                    id=mid,
                    runtime_message_id=message.id,
                    conversation_id=conversation.id,
                    role=public["role"],
                    content="",
                    created_at=datetime.fromisoformat(stamp)
                    if stamp
                    else (conversation.created_at + timedelta(milliseconds=ref.original_index)),
                    feedback=MessageFeedbackBrief(rating=rating) if rating else None,
                    artifacts=artifacts.get(str(mid)),
                    usage=extract_usage_breakdown(
                        message,
                        cost_per_input_token=cost_in,
                        cost_per_output_token=cost_out,
                    ),
                )
            )
        await restore_settled_costs(db, conversation, rows)
    return MessagesEnvelope(
        conversation_source=conversation.source,
        messages=rows,
        active_run=ConversationRunHistoryResponse.model_validate(active) if active else None,
        latest_run=ConversationRunHistoryResponse.model_validate(latest) if latest else None,
        assistant_edit=_assistant_result(conversation, latest),
        total_estimated_cost=sum(
            row.usage.estimated_cost or 0.0 for row in rows if row.usage is not None
        ),
    )
