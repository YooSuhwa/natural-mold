"""Identify conversations whose raw titles, files and other copies cannot be reused."""

from uuid import UUID

from sqlalchemy import or_, select
from sqlalchemy.sql import Select

from app.models.conversation import Conversation
from app.models.conversation_run import ConversationRun
from app.models.guardrail_event import GuardrailEvent

REFUSED_INPUT_PREVIEW = "[처리되지 않은 요청]"


def protected_conversations(tenant_id: UUID) -> Select[tuple[UUID]]:
    runs = select(ConversationRun.conversation_id).where(
        or_(
            ConversationRun.is_active.is_(True),
            ConversationRun.input_preview == REFUSED_INPUT_PREVIEW,
            ConversationRun.error_code == "model_refused",
        )
    )
    blocks = select(GuardrailEvent.conversation_id).where(
        GuardrailEvent.tenant_id == tenant_id, GuardrailEvent.action == "block"
    )
    return select(Conversation.id).where(
        Conversation.tenant_id == tenant_id,
        or_(Conversation.id.in_(runs), Conversation.id.in_(blocks)),
    )
