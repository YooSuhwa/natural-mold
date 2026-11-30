"""Store each user's own choices among registered settings."""

import sqlalchemy as sa

from alembic import op

revision = "i53_user_preferences"
down_revision = "i52_ag_ui_queue_claim_guard"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("users", sa.Column("preferences", sa.JSON(), nullable=False, server_default="{}"))


def downgrade() -> None:
    op.drop_column("users", "preferences")
