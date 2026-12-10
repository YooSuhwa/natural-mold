"""Pin how a guardrail template forwards warnings on subsequent turns."""

import sqlalchemy as sa

from alembic import op

revision = "i57_guardrail_warning_history"
down_revision = "i56_steer_approval_binding"
branch_labels = None
depends_on = None

_TABLES = ("guardrail_templates", "guardrail_template_versions")


def upgrade() -> None:
    for table in _TABLES:
        op.add_column(
            table,
            sa.Column(
                "replace_warning_history", sa.Boolean(), nullable=False, server_default=sa.false()
            ),
        )


def downgrade() -> None:
    for table in _TABLES:
        op.drop_column(table, "replace_warning_history")
