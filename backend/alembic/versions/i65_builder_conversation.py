"""Bind existing builder sessions to private AG-UI conversations."""

import sqlalchemy as sa

from alembic import op

revision = "i65_builder_conversation"
down_revision = "i64_steer_completion_intent"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("builder_sessions", sa.Column("conversation_id", sa.Uuid()))
    op.create_foreign_key(
        "fk_builder_sessions_conversation_id",
        "builder_sessions",
        "conversations",
        ["conversation_id"],
        ["id"],
        ondelete="SET NULL",
    )
    op.create_unique_constraint(
        "uq_builder_sessions_conversation_id", "builder_sessions", ["conversation_id"]
    )


def downgrade() -> None:
    op.drop_constraint("uq_builder_sessions_conversation_id", "builder_sessions", type_="unique")
    op.drop_constraint(
        "fk_builder_sessions_conversation_id", "builder_sessions", type_="foreignkey"
    )
    op.drop_column("builder_sessions", "conversation_id")
