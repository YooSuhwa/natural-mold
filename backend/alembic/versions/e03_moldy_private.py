"""Keep short-lived text apart from history and bind its lease to the current login."""

import sqlalchemy as sa

from alembic import op
from app.migrations.org_authz_v1.rls_policies import create_policy_sql, enable_sql, table_policy

revision = "e03_moldy_private"
down_revision = "e02_moldy_marker"
branch_labels = None
depends_on = None
TABLES = ("moldy_private_sessions", "private_text_slots")


def upgrade() -> None:
    op.add_column(
        "login_sessions",
        sa.Column("private_epoch", sa.Integer(), nullable=False, server_default="0"),
    )
    op.execute("""
        CREATE TABLE moldy_private_sessions (
            id UUID PRIMARY KEY,
            org_id UUID NOT NULL,
            tenant_id UUID NOT NULL,
            user_id UUID NOT NULL REFERENCES users(id) ON DELETE CASCADE,
            login_id UUID NOT NULL REFERENCES login_sessions(id) ON DELETE CASCADE,
            login_epoch INTEGER NOT NULL,
            model_id UUID NOT NULL,
            policy_version VARCHAR NOT NULL,
            expires_at TIMESTAMP WITH TIME ZONE NOT NULL,
            resume_digest VARCHAR(64) NOT NULL,
            lease_digest VARCHAR(64),
            encrypted VARCHAR,
            revision INTEGER NOT NULL,
            pending UUID,
            created_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL,
            updated_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL,
            CONSTRAINT fk_moldy_private_sessions_org_id_organizations FOREIGN KEY(org_id,tenant_id)
                REFERENCES organizations(id,tenant_id) ON DELETE CASCADE
        )
    """)
    op.create_index("ix_moldy_private_expiry", TABLES[0], ["expires_at"])
    op.create_index("ix_moldy_private_login", TABLES[0], ["login_id"])
    op.execute("""
        CREATE TABLE private_text_slots (
            id UUID PRIMARY KEY,
            tenant_id UUID NOT NULL REFERENCES tenants(id) ON DELETE CASCADE,
            expires_at TIMESTAMP WITH TIME ZONE NOT NULL
        )
    """)
    op.create_index("ix_private_text_slots_tenant_id", TABLES[1], ["tenant_id"])
    quote = op.get_bind().dialect.identifier_preparer.quote
    for name in TABLES:
        for sql in create_policy_sql(quote, table_policy(quote, name)):
            op.execute(sql)
    for sql in enable_sql(quote, TABLES):
        op.execute(sql)


def downgrade() -> None:
    op.execute("SET LOCAL app.scope = 'platform'")
    op.execute("LOCK TABLE moldy_private_sessions, private_text_slots IN ACCESS EXCLUSIVE MODE")
    for name in TABLES:
        if op.get_bind().scalar(sa.select(sa.literal(1)).select_from(sa.table(name)).limit(1)):
            raise RuntimeError("End temporary sessions and release private text slots first")
    for name in TABLES:
        op.drop_table(name)
    op.drop_column("login_sessions", "private_epoch")
