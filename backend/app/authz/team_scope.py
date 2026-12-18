"""Ownership joins for execution participants and measured team spend."""

from sqlalchemy import and_
from sqlalchemy.sql.elements import ColumnElement

from app.models.conversation_run import ConversationRun
from app.models.execution_contract import Participant
from app.models.spend_event import SpendEvent
from app.models.team import Team


def participant_matches_team() -> ColumnElement[bool]:
    return and_(
        Participant.caller_user_id == Team.user_id,
        Participant.tenant_id == Team.tenant_id,
        Participant.org_id == Team.org_id,
    )


def spend_matches_run() -> ColumnElement[bool]:
    return and_(
        SpendEvent.tenant_id == ConversationRun.tenant_id,
        SpendEvent.org_id == ConversationRun.org_id,
        SpendEvent.user_id == ConversationRun.user_id,
        SpendEvent.agent_id == ConversationRun.agent_id,
    )
