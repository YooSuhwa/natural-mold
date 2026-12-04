"""Bind native run attribution to the Room request that authorized the run."""

from sqlalchemy import SQLColumnExpression, and_, case

from app.models.conversation_run import ConversationRun
from app.models.room_work import RoomRequest


def matches_room_source() -> SQLColumnExpression[bool]:
    automated = RoomRequest.automation_event_id.is_not(None)
    return and_(
        ConversationRun.run_source == case((automated, "TRIGGER"), else_="CHAT"),
        ConversationRun.invoker_type == case((automated, "schedule"), else_="user"),
    )
