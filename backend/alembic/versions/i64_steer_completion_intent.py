"""Persist the user's completion-race choice with a steer receipt."""

import sqlalchemy as sa

from alembic import op

revision = "i64_steer_completion_intent"
down_revision = "i63_ag_ui_run_display"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("conversation_run_steers", sa.Column("queue_if_completed", sa.Boolean()))


def downgrade() -> None:
    op.drop_column("conversation_run_steers", "queue_if_completed")
