"""Attach refresh chains to individually revocable sign-ins."""

import sqlalchemy as sa

from alembic import op
from app.config import settings
from app.migrations.org_authz_v1.rls_policies import create_policy_sql, enable_sql, table_policy

revision = "i108_login_sessions"
down_revision = "i107_share_versions"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "login_sessions",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column(
            "user_id", sa.Uuid(), sa.ForeignKey("users.id", ondelete="CASCADE"), nullable=False
        ),
        sa.Column("auth_method", sa.String(64)),
        sa.Column(
            "sso_connection_id", sa.Uuid(), sa.ForeignKey("sso_connections.id", ondelete="SET NULL")
        ),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("revoked_at", sa.DateTime(timezone=True)),
        sa.Column("revoke_reason", sa.String(64)),
    )
    for key in ("user_id", "expires_at"):
        op.create_index("ix_login_sessions_" + key, "login_sessions", [key])
    with op.batch_alter_table("refresh_tokens") as batch:
        batch.add_column(sa.Column("login_session_id", sa.Uuid()))
        batch.create_foreign_key("fk_refresh_login", "login_sessions", ["login_session_id"], ["id"])
        batch.create_index("ix_refresh_tokens_login_session_id", ["login_session_id"])
    bind = op.get_bind()
    if bind.dialect.name == "postgresql":
        quote = bind.dialect.identifier_preparer.quote
        for statement in create_policy_sql(quote, table_policy(quote, "login_sessions")):
            op.execute(sa.text(statement))
        if settings.db_rls_enabled:
            for statement in enable_sql(quote, ["login_sessions"]):
                op.execute(sa.text(statement))


def downgrade() -> None:
    with op.batch_alter_table("refresh_tokens") as batch:
        batch.drop_index("ix_refresh_tokens_login_session_id")
        batch.drop_constraint("fk_refresh_login", type_="foreignkey")
        batch.drop_column("login_session_id")
    op.drop_table("login_sessions")
