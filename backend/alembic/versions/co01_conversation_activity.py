"""Order conversations by their last message instead of the last write to the row."""

from alembic import op

revision = "co01_conversation_activity"
down_revision = "st01_schedule_stop"
branch_labels = None
depends_on = None

_OLD, _NEW = "ix_conversations_owner_org_updated", "ix_conversations_owner_org_activity"


def upgrade() -> None:
    op.execute("SET LOCAL row_security = off")
    op.execute(
        "UPDATE conversations SET last_activity_at = last_unread_at AT TIME ZONE 'UTC' "
        "WHERE last_unread_at AT TIME ZONE 'UTC' > last_activity_at"
    )
    op.create_index(_NEW, "conversations", ["user_id", "org_id", "last_activity_at"])
    op.drop_index(_OLD, "conversations")


def downgrade() -> None:
    op.create_index(_OLD, "conversations", ["user_id", "org_id", "updated_at"])
    op.drop_index(_NEW, "conversations")
