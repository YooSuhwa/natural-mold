"""Keep measured caller breakdowns and rotate failed pending batches."""

import sqlalchemy as sa

from alembic import op

revision = "i111_spend_breakdown"
down_revision = "i110_spend_events"
branch_labels = None
depends_on = None


def upgrade() -> None:
    for name in ("usage_id", "org_id"):
        op.add_column("spend_events", sa.Column(name, sa.Uuid()))
    for target in ("user", "agent", "model"):
        op.add_column(
            "spend_events",
            sa.Column(
                f"{target}_id", sa.Uuid(), sa.ForeignKey(f"{target}s.id", ondelete="SET NULL")
            ),
        )
    op.add_column("spend_events", sa.Column("spent_on", sa.Date()))
    for name in ("tokens_in", "tokens_out", "request_count"):
        op.add_column("spend_events", sa.Column(name, sa.Integer()))
    op.add_column("spend_events", sa.Column("cost_usd", sa.Numeric(20, 8)))
    op.add_column(
        "spend_events", sa.Column("attempts", sa.Integer(), nullable=False, server_default="0")
    )
    op.create_index("ix_spend_events_usage_id", "spend_events", ["usage_id"])
    op.create_index("ix_spend_events_caller_day", "spend_events", ["user_id", "spent_on"])


def downgrade() -> None:
    if op.get_bind().scalar(sa.text("SELECT 1 FROM spend_events WHERE settled_at IS NULL LIMIT 1")):
        raise RuntimeError("Drain pending spend events before downgrade")
    op.drop_index("ix_spend_events_caller_day", table_name="spend_events")
    op.drop_index("ix_spend_events_usage_id", table_name="spend_events")
    for name in (
        "usage_id",
        "org_id",
        "user_id",
        "agent_id",
        "model_id",
        "spent_on",
        "tokens_in",
        "tokens_out",
        "request_count",
        "cost_usd",
        "attempts",
    ):
        op.drop_column("spend_events", name)
