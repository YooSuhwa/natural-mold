"""Retain the digest of the original schedule instruction across admission."""

import sqlalchemy as sa

from alembic import op

revision = "g00_trigger_input_hash"
down_revision = "gw05_tool_limits"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("agent_trigger_runs", sa.Column("input_sha256", sa.String(64)))


def downgrade() -> None:
    op.drop_column("agent_trigger_runs", "input_sha256")
