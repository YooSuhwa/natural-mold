"""D inspection lifecycle, pinned usage and in-app notices."""

import sqlalchemy as sa

from alembic import op

revision = "i120d_intake_lifecycle"
down_revision = "i119d_skill_intake"
branch_labels = None
depends_on = None
_NEW_KIND = "skill.inspection"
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
    "room.proposal",
)


def _notices(kinds):
    op.drop_constraint("ck_notifications_kind", "notifications", type_="check")
    op.create_check_constraint(
        "ck_notifications_kind", "notifications", "kind IN (" + ",".join(map(repr, kinds)) + ")"
    )


def upgrade():
    _notices((*_BEFORE, _NEW_KIND))
    op.add_column("skill_installations", sa.Column("grace_until", sa.DateTime(timezone=True)))
    op.add_column("skill_usage_events", sa.Column("skill_revision_id", sa.Uuid()))
    op.add_column("skill_usage_events", sa.Column("execution_tree_hash", sa.String(64)))


def downgrade():
    if op.get_bind().scalar(
        sa.text("""
        SELECT EXISTS(SELECT 1 FROM notifications WHERE kind='skill.inspection')
        OR EXISTS(SELECT 1 FROM skill_installations WHERE grace_until IS NOT NULL)
        OR EXISTS(SELECT 1 FROM skill_usage_events WHERE skill_revision_id IS NOT NULL
        OR execution_tree_hash IS NOT NULL)
    """)
    ):
        raise RuntimeError("retain skill lifecycle records")
    _notices(_BEFORE)
    op.drop_column("skill_installations", "grace_until")
    op.drop_column("skill_usage_events", "skill_revision_id")
    op.drop_column("skill_usage_events", "execution_tree_hash")
