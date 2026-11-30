"""Allow persisted audit events for the pseudonymize action."""

import sqlalchemy as sa

from alembic import op

revision = "i55_guardrail_event_action"
down_revision = "i54_held_run_steers"
branch_labels = None
depends_on = None


def upgrade() -> None:
    with op.batch_alter_table("guardrail_events") as batch:
        batch.alter_column("action", existing_type=sa.String(10), type_=sa.String(32))


def downgrade() -> None:
    # PostgreSQL rejects narrowing when a longer audit value exists, preserving the rows.
    with op.batch_alter_table("guardrail_events") as batch:
        batch.alter_column("action", existing_type=sa.String(32), type_=sa.String(10))
