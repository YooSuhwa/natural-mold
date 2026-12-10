"""Store pending email signup attempts and shared request limits."""

import sqlalchemy as sa

from alembic import op
from app.config import settings
from app.migrations.org_authz_v1.rls_policies import create_policy_sql, enable_sql, table_policy

revision = "i103_signup_challenges"
down_revision = "i102_account_mail_outbox"
branch_labels = None
depends_on = None

_CHALLENGES = "account_signup_challenges"
_LIMITS = "account_mail_limits"


def upgrade() -> None:
    op.create_table(
        _CHALLENGES,
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("email", sa.String(255), nullable=False),
        sa.Column("encrypted_profile", sa.Text(), nullable=False),
        sa.Column("code_digest", sa.String(64), nullable=False),
        sa.Column("attempts", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("code_expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("resend_after", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_table(
        _LIMITS,
        sa.Column("bucket", sa.String(96), primary_key=True),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("count", sa.Integer(), nullable=False),
    )
    op.create_index("ix_account_signup_challenges_email", _CHALLENGES, ["email"])
    op.create_index("ix_account_signup_challenges_expires_at", _CHALLENGES, ["expires_at"])
    op.create_index("ix_account_mail_limits_expires_at", _LIMITS, ["expires_at"])
    bind = op.get_bind()
    if bind.dialect.name != "postgresql":
        return
    quote = bind.dialect.identifier_preparer.quote
    for name in (_CHALLENGES, _LIMITS):
        for statement in create_policy_sql(quote, table_policy(quote, name)):
            op.execute(sa.text(statement))
    if settings.db_rls_enabled:
        for statement in enable_sql(quote, [_CHALLENGES, _LIMITS]):
            op.execute(sa.text(statement))


def downgrade() -> None:
    op.drop_table(_LIMITS)
    op.drop_table(_CHALLENGES)
