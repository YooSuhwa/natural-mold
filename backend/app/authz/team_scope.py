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


def spend_matches_run(
    run: ConversationRun | type[ConversationRun] = ConversationRun,
) -> ColumnElement[bool]:
    return and_(
        SpendEvent.tenant_id == run.tenant_id,
        SpendEvent.org_id == run.org_id,
        SpendEvent.user_id == run.user_id,
        SpendEvent.agent_id == run.agent_id,
    )
