"""Rate-limit code confirmation for existing local accounts."""

import sqlalchemy as sa

from alembic import op

revision = "i105_email_verify_attempts"
down_revision = "i104_account_session_version"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "users", sa.Column("email_verify_attempts", sa.Integer, nullable=False, server_default="0")
    )


def downgrade() -> None:
    op.drop_column("users", "email_verify_attempts")
