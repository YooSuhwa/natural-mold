"""Allow requester notifications for manager proposals."""

import sqlalchemy as sa

from alembic import op

revision = "i87_room_proposal_notice"
down_revision = "i86_room_work_notices"
branch_labels = None
depends_on = None

_BEFORE = (
    "access_request.created",
    "access_request.decided",
    "grant.received",
    "trigger.blocked",
    "connection.owner_needed",
    "delegation.broken",
    "ownership.transferred",
    "org.invitation",
    "tenant.limit_warning",
    "tenant.suspended",
    "marketplace.publish_requested",
    "marketplace.publish_decided",
    "usage.limit_warning",
    "agent_memo.proposal",
    "mcp_tool.review_needed",
    "approval.requested",
    "approval.expiring",
    "approval.decided",
    "emergency_stop.applied",
    "emergency_stop.released",
    "memory.consolidation_stopped",
    "workflow.notify",
    "workflow.schedule_paused",
    "chat_goal.completed",
    "chat_goal.blocked",
    "chat_task.completed",
    "room.mentioned",
    "room.completed",
    "room.failed",
    "room.question",
    "room.connection",
)
_ROOM = ("room.proposal",)


def _replace(kinds: tuple[str, ...]) -> None:
    with op.batch_alter_table("notifications") as batch:
        batch.drop_constraint("ck_notifications_kind", type_="check")
        batch.create_check_constraint(
            "ck_notifications_kind", "kind IN (" + ",".join(repr(v) for v in kinds) + ")"
        )


def upgrade() -> None:
    _replace((*_BEFORE, *_ROOM))


def downgrade() -> None:
    if op.get_bind().scalar(
        sa.text(
            "SELECT 1 FROM notifications WHERE kind IN ("
            + ",".join(repr(v) for v in _ROOM)
            + ") LIMIT 1"
        )
    ):
        raise RuntimeError("Retained Room notices require the expanded notification schema")
    _replace(_BEFORE)
