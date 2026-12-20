"""Ownership predicates of the approval chapter (feature plan v2 순번 13, chapter 17).

Kept in the authorization package like every other ownership predicate: the schedule
limit per person, the agents one person owns (an emergency stop of that person) and the
runs of the run status tab (runs I started and runs of agents I own), each inside one
company.
"""

from __future__ import annotations

from uuid import UUID

from sqlalchemy import ColumnElement, SQLColumnExpression, and_, or_, select

from app.authz.org_context import OrgContext
from app.models.agent import Agent
from app.models.agent_trigger import AgentTrigger
from app.models.approval_request import ApprovalRequest
from app.models.conversation import ROOM_SOURCE, Conversation
from app.models.conversation_run import ConversationRun
from app.models.emergency_stop import EmergencyStop
from app.models.skill_execution import SkillPlan, SkillPlanRun


def active_agent_stop(
    tenant_id: UUID,
    agent_id: UUID | SQLColumnExpression[UUID],
    owner_id: UUID | SQLColumnExpression[UUID] | None,
) -> ColumnElement[bool]:
    """Both an agent stop and its owner's stop withdraw the physical run audience."""
    return and_(
        EmergencyStop.tenant_id == tenant_id,
        EmergencyStop.status == "active",
        or_(
            and_(EmergencyStop.scope_type == "agent", EmergencyStop.scope_id == agent_id),
            and_(EmergencyStop.scope_type == "user", EmergencyStop.scope_id == owner_id),
        ),
    )


def schedules_of_person(context: OrgContext) -> ColumnElement[bool]:
    """The caller's schedules in the current company (17.3 limit per person)."""
    return and_(
        AgentTrigger.user_id == context.user_id, AgentTrigger.tenant_id == context.tenant_id
    )


def agents_of_person(tenant_id: UUID, user_id: UUID) -> ColumnElement[bool]:
    """Every agent one person owns in a company (17.4 stop of a person)."""
    return and_(Agent.user_id == user_id, Agent.tenant_id == tenant_id)


def runs_started_or_owned(context: OrgContext) -> ColumnElement[bool]:
    """Runs I started or of agents I own, in the current company (17.2 run status).

    The query must outer-join ``Agent`` on ``ConversationRun.agent_id``.
    """
    return and_(
        ConversationRun.tenant_id == context.tenant_id,
        ~select(Conversation.id)
        .where(
            Conversation.id == ConversationRun.conversation_id, Conversation.source == ROOM_SOURCE
        )
        .exists(),
        or_(ConversationRun.user_id == context.user_id, Agent.user_id == context.user_id),
    )


def skill_approval_scope(row: ApprovalRequest, call_id: str) -> ColumnElement[bool]:
    """Constrain both the physical run link and its plan to the approving subject."""
    return and_(
        SkillPlanRun.run_id == row.run_id,
        SkillPlanRun.call_id == call_id,
        SkillPlanRun.tenant_id == row.tenant_id,
        SkillPlanRun.org_id == row.org_id,
        SkillPlanRun.user_id == row.subject_user_id,
        SkillPlanRun.conversation_id == row.conversation_id,
        SkillPlan.tenant_id == row.tenant_id,
        SkillPlan.org_id == row.org_id,
        SkillPlan.user_id == row.subject_user_id,
        SkillPlan.conversation_id == row.conversation_id,
        SkillPlan.call_id == call_id,
    )


__all__ = [
    "agents_of_person",
    "runs_started_or_owned",
    "schedules_of_person",
    "skill_approval_scope",
]
