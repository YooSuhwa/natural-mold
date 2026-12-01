"""Scope message feedback to its author and the already authorized conversation."""

from uuid import UUID

from sqlalchemy import and_
from sqlalchemy.sql.elements import ColumnElement

from app.models.message_feedback import MessageFeedback


def owned_feedback_predicate(conversation_id: UUID, user_id: UUID) -> ColumnElement[bool]:
    return and_(
        MessageFeedback.conversation_id == conversation_id,
        MessageFeedback.user_id == user_id,
    )
