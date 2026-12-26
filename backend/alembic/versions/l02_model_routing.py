"""A run's chosen model, and when a provider stops serving a model.

Revision ID: l02_model_routing
Revises: l01_llm_gateway
"""

from __future__ import annotations

import sqlalchemy as sa

from alembic import op

revision = "l02_model_routing"
down_revision = "l01_llm_gateway"
branch_labels = None
depends_on = None

LINKS = (("conversation_runs", "routed_model_id"), ("models", "successor_model_id"))


def upgrade() -> None:
    op.add_column("models", sa.Column("retires_on", sa.Date()))
    op.add_column("conversation_runs", sa.Column("model_routing", sa.JSON(none_as_null=True)))
    for table, column in LINKS:
        op.add_column(table, sa.Column(column, sa.Uuid()))
        op.create_foreign_key(
            f"fk_{table}_{column}", table, "models", [column], ["id"], ondelete="SET NULL"
        )


def downgrade() -> None:
    for table, column in LINKS:
        op.drop_constraint(f"fk_{table}_{column}", table, type_="foreignkey")
        op.drop_column(table, column)
    op.drop_column("conversation_runs", "model_routing")
    op.drop_column("models", "retires_on")
