import sqlalchemy as sa

from alembic import op
from app.migrations.org_authz_v1.rls_policies import create_policy_sql, enable_sql, table_policy

revision = "e04_moldy_access"
down_revision = "e03_moldy_private"
branch_labels = None
depends_on = None
TABLES = (
    "moldy_access_preferences",
    "moldy_access_sessions",
    "moldy_access_inputs",
    "moldy_private_drafts",
)


def upgrade() -> None:
    op.execute("""
        CREATE TABLE moldy_access_preferences (
            profile_id UUID NOT NULL,
            main_conversation_id UUID NOT NULL,
            main_generation INTEGER NOT NULL,
            preferred VARCHAR(12) NOT NULL,
            version INTEGER NOT NULL,
            read_epoch INTEGER NOT NULL,
            defer_bundle BOOLEAN DEFAULT false NOT NULL,
            user_id UUID NOT NULL,
            org_id UUID NOT NULL,
            tenant_id UUID NOT NULL,
            id UUID NOT NULL,
            updated_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL,
            created_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL,
            PRIMARY KEY (id),
            FOREIGN KEY(tenant_id, org_id, user_id, profile_id) REFERENCES moldy_profiles
                (tenant_id, org_id, user_id, id) ON DELETE CASCADE,
            UNIQUE (tenant_id, org_id, user_id, id),
            UNIQUE (tenant_id, org_id, user_id, profile_id, main_conversation_id, main_generation),
            CHECK (preferred IN ('read_only','standard')),
            CHECK (main_generation >= 0 AND version > 0 AND read_epoch >= 0),
            FOREIGN KEY(main_conversation_id) REFERENCES conversations (id) ON DELETE CASCADE,
            FOREIGN KEY(user_id) REFERENCES users (id) ON DELETE CASCADE
        )
    """)
    op.execute("""
        CREATE TABLE moldy_access_sessions (
            preference_id UUID NOT NULL,
            login_id UUID NOT NULL,
            login_epoch INTEGER NOT NULL,
            context_revision INTEGER NOT NULL,
            revision VARCHAR(64) NOT NULL,
            policy_digest VARCHAR(64) NOT NULL,
            scope_digest VARCHAR(64) NOT NULL,
            action_id VARCHAR(64) NOT NULL,
            preview_expires_at TIMESTAMP WITH TIME ZONE NOT NULL,
            confirmed_at TIMESTAMP WITH TIME ZONE,
            expires_at TIMESTAMP WITH TIME ZONE NOT NULL,
            revoked_at TIMESTAMP WITH TIME ZONE,
            user_id UUID NOT NULL,
            org_id UUID NOT NULL,
            tenant_id UUID NOT NULL,
            id UUID NOT NULL,
            updated_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL,
            created_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL,
            PRIMARY KEY (id),
            FOREIGN KEY(tenant_id, org_id, user_id, preference_id) REFERENCES
                moldy_access_preferences (tenant_id, org_id, user_id, id) ON DELETE CASCADE,
            CHECK (login_epoch >= 0 AND context_revision > 0),
            CHECK (confirmed_at IS NULL OR confirmed_at < preview_expires_at),
            CHECK (confirmed_at IS NULL OR confirmed_at < expires_at),
            FOREIGN KEY(login_id) REFERENCES login_sessions (id) ON DELETE CASCADE,
            FOREIGN KEY(user_id) REFERENCES users (id) ON DELETE CASCADE
        )
    """)
    op.execute("""
        CREATE INDEX ix_moldy_access_expiry ON moldy_access_sessions (expires_at)
    """)
    op.execute("""
        CREATE INDEX ix_moldy_access_login ON moldy_access_sessions (login_id)
    """)
    op.execute("""
        CREATE UNIQUE INDEX uq_moldy_access_grant ON moldy_access_sessions (preference_id,
                login_id) WHERE confirmed_at IS NOT NULL AND revoked_at IS NULL
    """)
    op.execute("""
        CREATE TABLE moldy_access_inputs (
            preference_id UUID NOT NULL,
            input_id UUID NOT NULL,
            effective VARCHAR(12) NOT NULL,
            revision VARCHAR(64) NOT NULL,
            grant_id UUID,
            read_epoch INTEGER NOT NULL,
            policy_digest VARCHAR(64) NOT NULL,
            scope_digest VARCHAR(64) NOT NULL,
            user_id UUID NOT NULL,
            org_id UUID NOT NULL,
            tenant_id UUID NOT NULL,
            id UUID NOT NULL,
            updated_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL,
            created_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL,
            PRIMARY KEY (id),
            FOREIGN KEY(tenant_id, org_id, user_id, preference_id) REFERENCES
                moldy_access_preferences (tenant_id, org_id, user_id, id) ON DELETE CASCADE,
            CHECK (effective IN ('read_only','standard','full')),
            CHECK (effective <> 'full' OR grant_id IS NOT NULL),
            CHECK (read_epoch >= 0),
            UNIQUE (input_id),
            FOREIGN KEY(input_id) REFERENCES conversation_run_inputs (id) ON DELETE CASCADE,
            FOREIGN KEY(user_id) REFERENCES users (id) ON DELETE CASCADE
        )
    """)
    op.execute("""
        CREATE TABLE moldy_private_drafts (
            preference_id UUID NOT NULL,
            command_id UUID NOT NULL,
            content_digest VARCHAR(64) NOT NULL,
            policy_version VARCHAR(64) NOT NULL,
            encrypted VARCHAR NOT NULL,
            user_id UUID NOT NULL,
            org_id UUID NOT NULL,
            tenant_id UUID NOT NULL,
            id UUID NOT NULL,
            updated_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL,
            created_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL,
            PRIMARY KEY (id),
            FOREIGN KEY(tenant_id, org_id, user_id, preference_id) REFERENCES
                moldy_access_preferences (tenant_id, org_id, user_id, id) ON DELETE CASCADE,
            UNIQUE (preference_id, command_id),
            FOREIGN KEY(user_id) REFERENCES users (id) ON DELETE CASCADE
        )
    """)
    op.execute("""
        CREATE INDEX ix_moldy_private_drafts_list ON moldy_private_drafts (preference_id,
                created_at)
    """)

    quote = op.get_bind().dialect.identifier_preparer.quote
    for name in TABLES:
        for sql in create_policy_sql(quote, table_policy(quote, name)):
            op.execute(sql)
    for sql in enable_sql(quote, TABLES):
        op.execute(sql)


def downgrade() -> None:
    op.execute("SET LOCAL app.scope = 'platform'")
    for name in TABLES:
        op.execute(f"LOCK TABLE {name} IN ACCESS EXCLUSIVE MODE")
        if op.get_bind().scalar(sa.select(sa.literal(1)).select_from(sa.table(name)).limit(1)):
            raise RuntimeError("Retain the access schema while preferences or drafts exist")
    for name in reversed(TABLES):
        op.drop_table(name)
