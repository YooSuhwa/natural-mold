"""Associate tool receipts with approval grants and a transport-neutral outcome."""

import sqlalchemy as sa

from alembic import op

revision = "gw03_receipt_outcome"
down_revision = "gw02_approval_grants"
branch_labels = None
depends_on = None

_TABLE = "conversation_run_tool_receipts"


def upgrade() -> None:
    with op.batch_alter_table(_TABLE) as batch:
        batch.add_column(sa.Column("resource_key", sa.String(120)))
        batch.add_column(sa.Column("approval_grant_id", sa.Uuid()))
        batch.add_column(sa.Column("outcome", sa.String(20)))
        batch.create_foreign_key(
            "fk_run_tool_receipt_grant",
            "approval_grants",
            ["approval_grant_id"],
            ["id"],
            ondelete="SET NULL",
        )
        batch.create_check_constraint(
            "ck_run_tool_receipt_outcome",
            "outcome IS NULL OR outcome IN ('success','tool_error','refused','timeout','unknown')",
        )


def downgrade() -> None:
    with op.batch_alter_table(_TABLE) as batch:
        batch.drop_constraint("ck_run_tool_receipt_outcome", type_="check")
        batch.drop_constraint("fk_run_tool_receipt_grant", type_="foreignkey")
        batch.drop_column("outcome")
        batch.drop_column("approval_grant_id")
        batch.drop_column("resource_key")
