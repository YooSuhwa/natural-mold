"""Keep auxiliary call attribution after deleting the original conversation."""

import sqlalchemy as sa

from alembic import op

revision = "l03_origin_run"
down_revision = "s02_skill_evaluation_trials"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("execution_requests", sa.Column("origin_run_id", sa.Uuid()))


def downgrade() -> None:
    op.drop_column("execution_requests", "origin_run_id")
