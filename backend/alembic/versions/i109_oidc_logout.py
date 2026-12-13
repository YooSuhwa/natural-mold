"""Optional provider logout for positively identified OIDC sign-ins."""

import sqlalchemy as sa

from alembic import op

revision = "i109_oidc_logout"
down_revision = "i108_login_sessions"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "sso_connections",
        sa.Column("idp_logout_enabled", sa.Boolean(), nullable=False, server_default=sa.false()),
    )
    op.add_column("login_sessions", sa.Column("oidc_config_hash", sa.String(64)))


def downgrade() -> None:
    op.drop_column("login_sessions", "oidc_config_hash")
    op.drop_column("sso_connections", "idp_logout_enabled")
