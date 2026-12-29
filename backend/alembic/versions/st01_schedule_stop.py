"""A schedule may stop itself when the condition its owner wrote is met."""

import sqlalchemy as sa

from alembic import op

revision = "st01_schedule_stop"
down_revision = "sh01_share_snapshot"
branch_labels = None
depends_on = None


def upgrade() -> None:
    for table in ("agent_triggers", "agent_trigger_runs"):
        with op.batch_alter_table(table) as batch:
            batch.add_column(sa.Column("stop_condition", sa.String(500), nullable=True))
            batch.add_column(sa.Column("stop_reason", sa.String(500), nullable=True))
    with op.batch_alter_table("agent_trigger_runs") as batch:
        batch.add_column(sa.Column("stop_condition_sha256", sa.String(64), nullable=True))


def downgrade() -> None:
    with op.batch_alter_table("agent_trigger_runs") as batch:
        batch.drop_column("stop_condition_sha256")
    for table in ("agent_trigger_runs", "agent_triggers"):
        with op.batch_alter_table(table) as batch:
            batch.drop_column("stop_reason")
            batch.drop_column("stop_condition")
