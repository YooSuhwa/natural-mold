"""Store the shared office appearance and its independent revision on each agent."""

import sqlalchemy as sa

from alembic import op

revision = "i100_agent_office_appearance"
down_revision = "i99_member_weekly_limit"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("agents", sa.Column("office_appearance", sa.JSON(none_as_null=True)))
    op.add_column(
        "agents",
        sa.Column("office_appearance_version", sa.Integer(), nullable=False, server_default="0"),
    )


def downgrade() -> None:
    op.drop_column("agents", "office_appearance_version")
    op.drop_column("agents", "office_appearance")
