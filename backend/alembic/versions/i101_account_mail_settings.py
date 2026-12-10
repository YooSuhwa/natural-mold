"""Keep account email settings in a platform-only singleton."""

import sqlalchemy as sa

from alembic import op
from app.config import settings
from app.migrations.org_authz_v1.rls_policies import create_policy_sql, enable_sql, table_policy

revision = "i101_account_mail_settings"
down_revision = "i100_agent_office_appearance"
branch_labels = None
depends_on = None

_TABLE = "account_mail_settings"


def upgrade() -> None:
    op.create_table(
        _TABLE,
        sa.Column("id", sa.Integer, primary_key=True, autoincrement=False),
        sa.Column("candidate", sa.Text),
        sa.Column("candidate_from", sa.String(320)),
        sa.Column("active", sa.Text),
        sa.Column("active_from", sa.String(320)),
        sa.Column("candidate_key_id", sa.String(32)),
        sa.Column("active_key_id", sa.String(32)),
        sa.Column("test_digest", sa.String(64)),
        sa.Column("test_state", sa.String(16)),
        sa.Column("tested_at", sa.DateTime(timezone=True)),
        sa.CheckConstraint("id = 1", name="ck_account_mail_settings_singleton"),
    )
    op.execute(sa.text("INSERT INTO account_mail_settings (id) VALUES (1)"))
    bind = op.get_bind()
    if bind.dialect.name == "postgresql":
        quote = bind.dialect.identifier_preparer.quote
        for statement in create_policy_sql(quote, table_policy(quote, _TABLE)):
            op.execute(sa.text(statement))
        if settings.db_rls_enabled:
            for statement in enable_sql(quote, [_TABLE]):
                op.execute(sa.text(statement))


def downgrade() -> None:
    op.drop_table(_TABLE)
