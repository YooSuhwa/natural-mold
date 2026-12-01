"""Bind editing Assistant conversations to their target and panel."""

import sqlalchemy as sa

from alembic import op

revision = "i66_assistant_conversation"
down_revision = "i65_builder_conversation"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("conversations", sa.Column("assistant_target_id", sa.Uuid()))
    op.add_column("conversations", sa.Column("assistant_panel", sa.String(20)))
    op.add_column("conversations", sa.Column("assistant_initial_text", sa.Text()))
    op.add_column("conversations", sa.Column("assistant_creation_digest", sa.String(64)))
    op.create_foreign_key(
        "fk_conversations_assistant_target",
        "conversations",
        "agents",
        ["assistant_target_id"],
        ["id"],
        ondelete="SET NULL",
    )
    op.create_index(
        "ix_conversations_assistant_target_id", "conversations", ["assistant_target_id"]
    )


def downgrade() -> None:
    op.drop_index("ix_conversations_assistant_target_id", table_name="conversations")
    op.drop_constraint("fk_conversations_assistant_target", "conversations", type_="foreignkey")
    op.drop_column("conversations", "assistant_panel")
    op.drop_column("conversations", "assistant_target_id")
    op.drop_column("conversations", "assistant_creation_digest")
    op.drop_column("conversations", "assistant_initial_text")
