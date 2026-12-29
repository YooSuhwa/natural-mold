"""Index organization activity windows and the attempts cursor."""

from alembic import op

revision = "o01_gateway_activity_indexes"
down_revision = "g01_gate_feedback"

_INDEXES = (
    ("ix_approval_grants_org_created", "approval_grants", ["org_id", "created_at"]),
    (
        "ix_execution_attempts_org_started",
        "execution_attempts",
        ["org_id", "started_at", "attempt_id"],
    ),
    (
        "ix_run_tool_receipts_org_created",
        "conversation_run_tool_receipts",
        ["org_id", "created_at"],
    ),
)


def upgrade() -> None:
    for name, table, columns in _INDEXES:
        op.create_index(name, table, columns)


def downgrade() -> None:
    for name, table, _ in reversed(_INDEXES):
        op.drop_index(name, table_name=table)
