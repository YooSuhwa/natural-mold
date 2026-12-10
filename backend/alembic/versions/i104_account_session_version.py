"""Add account session generations and index password reset digests."""

import sqlalchemy as sa

from alembic import op

revision = "i104_account_session_version"
down_revision = "i103_signup_challenges"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "users", sa.Column("session_version", sa.Integer, nullable=False, server_default="0")
    )
    op.create_index("ix_users_password_reset_token", "users", ["password_reset_token"])


def downgrade() -> None:
    op.drop_index("ix_users_password_reset_token", table_name="users")
    op.drop_column("users", "session_version")
