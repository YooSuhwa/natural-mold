"""Query boundaries for room-local agent admissions and their live sources."""

from sqlalchemy import ColumnElement, and_

from app.authz.org_context import OrgContext
from app.models.agent import AGENT_RUNTIME_PROFILE_STANDARD, Agent
from app.models.room import RoomAgent


def live_room_agent_predicate() -> ColumnElement[bool]:
    """A binding is eligible only while its admitted standard agent keeps its owner and scope."""
    return and_(
        RoomAgent.agent_id == Agent.id,
        RoomAgent.tenant_id == Agent.tenant_id,
        RoomAgent.org_id == Agent.org_id,
        RoomAgent.agent_owner_id_snapshot == Agent.user_id,
        Agent.archived_at.is_(None),
        Agent.runtime_profile == AGENT_RUNTIME_PROFILE_STANDARD,
        Agent.is_moldy_managed.is_(False),
    )


def owned_room_agent_predicate(context: OrgContext) -> ColumnElement[bool]:
    """Single-person rooms include only the caller's personal admissions."""
    return and_(
        RoomAgent.tenant_id == context.tenant_id,
        RoomAgent.org_id == context.org_id,
        RoomAgent.agent_owner_id_snapshot == context.user_id,
    )
