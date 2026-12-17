import sqlalchemy as sa

from alembic import op
from app.migrations.org_authz_v1.rls_policies import create_policy_sql, enable_sql, table_policy

revision = "c7118_team_policy"
down_revision = "i118_execution_contract"
branch_labels = None
depends_on = None
TABLES = ("team_settings",)


def upgrade() -> None:
    op.execute("""
        CREATE TABLE team_settings (
            agent_id UUID NOT NULL,
            revision INTEGER NOT NULL,
            team_parent BOOLEAN,
            team_peer BOOLEAN,
            tenant_id UUID NOT NULL,
            org_id UUID NOT NULL,
            user_id UUID NOT NULL,
            id UUID NOT NULL,
            created_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL,
            PRIMARY KEY (id),
            CONSTRAINT fk_team_settings_org_id_organizations FOREIGN KEY(org_id, tenant_id)
                REFERENCES organizations (id, tenant_id) ON DELETE CASCADE,
            FOREIGN KEY(agent_id, org_id, tenant_id) REFERENCES agents (id, org_id, tenant_id)
                ON DELETE CASCADE,
            UNIQUE (agent_id, revision),
            CHECK (revision>0)
        )
    """)
    quote = op.get_bind().dialect.identifier_preparer.quote
    for name in TABLES:
        for sql in create_policy_sql(quote, table_policy(quote, name)):
            op.execute(sql)
    for sql in enable_sql(quote, TABLES):
        op.execute(sql)


def downgrade() -> None:
    op.execute("SET LOCAL app.scope = 'platform'")
    db = op.get_bind()
    db.execute(sa.text("LOCK TABLE " + ", ".join(TABLES) + " IN ACCESS EXCLUSIVE MODE"))
    for name in TABLES:
        if db.scalar(sa.select(sa.literal(1)).select_from(sa.table(name)).limit(1)):
            raise RuntimeError("team evidence must be retained")
    for name in reversed(TABLES):
        op.drop_table(name)
