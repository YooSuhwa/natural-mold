"""Call-scoped authority and attempts for split team delegation."""

import sqlalchemy as sa

from alembic import op
from app.migrations.org_authz_v1.rls_policies import create_policy_sql, enable_sql, table_policy

revision = "c7118_team_calls"
down_revision = "c7118_team_receipts"
branch_labels = None
depends_on = None
TABLES = ("team_invocations", "team_invocation_attempts")


def upgrade() -> None:
    op.execute("""
        CREATE TABLE team_invocations (
        run_id UUID NOT NULL,
        call_id VARCHAR NOT NULL,
        namespace VARCHAR NOT NULL,
        path VARCHAR NOT NULL,
        child_agent_id UUID,
        delegation_id UUID NOT NULL,
        runtime_digest VARCHAR NOT NULL,
        arguments_digest VARCHAR NOT NULL,
        state VARCHAR NOT NULL,
        result VARCHAR,
        result_digest VARCHAR,
        collected_by VARCHAR,
        team_id UUID NOT NULL,
        tenant_id UUID NOT NULL,
        org_id UUID NOT NULL,
        user_id UUID NOT NULL,
        id UUID NOT NULL,
        created_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL,
        PRIMARY KEY (id),
        FOREIGN KEY(tenant_id, org_id, user_id, team_id) REFERENCES team_sessions (tenant_id,
        org_id, user_id, id) ON DELETE CASCADE,
        UNIQUE (tenant_id, org_id, user_id, id),
        UNIQUE (run_id, call_id),
        UNIQUE (team_id, delegation_id),
        FOREIGN KEY(run_id) REFERENCES conversation_runs (id) ON DELETE CASCADE,
        CHECK (state IN
        ('queued','running','waiting','done','returned','failed','cancelled','review')),
        CHECK ((state='returned')=(collected_by IS NOT NULL)),
        CHECK ((state IN ('done','returned'))=(result_digest IS NOT NULL AND result IS NOT
        NULL))
        )
    """)
    op.execute("""
        CREATE TABLE team_invocation_attempts (
        invocation_id UUID NOT NULL,
        generation INTEGER NOT NULL,
        lease_digest VARCHAR NOT NULL,
        authority_digest VARCHAR NOT NULL,
        state VARCHAR NOT NULL,
        checkpoint VARCHAR,
        tenant_id UUID NOT NULL,
        org_id UUID NOT NULL,
        user_id UUID NOT NULL,
        id UUID NOT NULL,
        created_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL,
        PRIMARY KEY (id),
        FOREIGN KEY(tenant_id, org_id, user_id, invocation_id) REFERENCES team_invocations
        (tenant_id, org_id, user_id, id) ON DELETE CASCADE,
        UNIQUE (invocation_id, generation),
        CHECK (generation>0 AND state IN
        ('ready','executing','waiting','finished','revoked','review'))
        )
    """)
    op.execute("""
        CREATE UNIQUE INDEX uq_team_invocation_active ON team_invocation_attempts
        (invocation_id) WHERE state IN ('ready','executing','waiting')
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
