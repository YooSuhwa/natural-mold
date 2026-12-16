"""A tool connection wait belongs to the user whose request it holds (2-5, 2-7)."""

from uuid import UUID

from sqlalchemy import and_
from sqlalchemy.sql.elements import ColumnElement

from app.models.tool_connection_wait import ToolConnectionWait


def owned_wait_predicate(user_id: UUID, org_id: UUID) -> ColumnElement[bool]:
    """The user's own waits in the organization; the company is matched by the caller."""
    return and_(ToolConnectionWait.user_id == user_id, ToolConnectionWait.org_id == org_id)
