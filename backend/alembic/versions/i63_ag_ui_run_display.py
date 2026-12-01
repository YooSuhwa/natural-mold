"""Store the prepared display projection of a completed AG-UI run."""

import sqlalchemy as sa

from alembic import op

revision = "i63_ag_ui_run_display"
down_revision = "i62_conversation_sandboxes"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("message_events", sa.Column("ag_ui_display", sa.JSON(), nullable=True))


def downgrade() -> None:
    op.drop_column("message_events", "ag_ui_display")
