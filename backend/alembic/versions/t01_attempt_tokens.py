"""When the token of a model send was used, so that it opens a key only once."""

import sqlalchemy as sa

from alembic import op

revision = "t01_attempt_tokens"
down_revision = "l02_model_routing"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("execution_attempts", sa.Column("token_used_at", sa.DateTime(timezone=True)))


def downgrade() -> None:
    op.drop_column("execution_attempts", "token_used_at")
