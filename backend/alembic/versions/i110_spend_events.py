"""Durable per-company spend requests and replay receipts. Never backfill old totals."""

import sqlalchemy as sa

from alembic import op
from app.config import settings
from app.migrations.org_authz_v1.rls_policies import create_policy_sql, enable_sql, table_policy

revision = "i110_spend_events"
down_revision = "i109_oidc_logout"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "spend_events",
        sa.Column("tenant_id", sa.Uuid, primary_key=True),
        sa.Column("event_id", sa.Uuid, primary_key=True),
        sa.Column("payload", sa.JSON(none_as_null=True)),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()
        ),
        sa.Column("settled_at", sa.DateTime(timezone=True)),
    )
    op.create_index(
        "ix_spend_events_pending",
        "spend_events",
        ["tenant_id", "created_at"],
        postgresql_where=sa.text("settled_at IS NULL"),
    )
    bind = op.get_bind()
    if bind.dialect.name == "postgresql":
        quote = bind.dialect.identifier_preparer.quote
        for statement in create_policy_sql(quote, table_policy(quote, "spend_events")):
            op.execute(sa.text(statement))
        if settings.db_rls_enabled:
            for statement in enable_sql(quote, ["spend_events"]):
                op.execute(sa.text(statement))


def downgrade() -> None:
    if op.get_bind().scalar(sa.text("SELECT 1 FROM spend_events WHERE settled_at IS NULL LIMIT 1")):
        raise RuntimeError("Drain pending spend events before downgrade")
    op.drop_table("spend_events")
