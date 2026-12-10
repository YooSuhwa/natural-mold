"""Bind workflow editing conversations to their private draft target."""

import sqlalchemy as sa

from alembic import op

revision = "i67_workflow_edit_conversation"
down_revision = "i66_assistant_conversation"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("conversations", sa.Column("workflow_edit_target_id", sa.Uuid()))
    op.create_foreign_key(
        "fk_conversations_workflow_edit_target",
        "conversations",
        "workflows",
        ["workflow_edit_target_id"],
        ["id"],
        ondelete="SET NULL",
    )
    op.create_index(
        "ix_conversations_workflow_edit_target_id", "conversations", ["workflow_edit_target_id"]
    )


def downgrade() -> None:
    op.drop_index("ix_conversations_workflow_edit_target_id", table_name="conversations")
    op.drop_constraint("fk_conversations_workflow_edit_target", "conversations", type_="foreignkey")
    op.drop_column("conversations", "workflow_edit_target_id")
