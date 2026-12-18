"""Attach company searches to S0 receipts."""

import sqlalchemy as sa

from alembic import op
from app.migrations.org_authz_v1.rls_policies import create_policy_sql, enable_sql, table_policy

revision = "a_db34_search"
down_revision = "a_db34_tool_plans"
branch_labels = None
depends_on = None
TABLES = ("research_runs", "research_attempts", "research_probes")


def upgrade():
    op.add_column("tool_request_plans", sa.Column("search_digest", sa.String(), nullable=True))
    op.execute("""
        CREATE TABLE research_runs (
            request_id UUID NOT NULL,
            tenant_id UUID NOT NULL,
            org_id UUID NOT NULL,
            scope_kind VARCHAR NOT NULL,
            run_id UUID NOT NULL,
            policy_digest VARCHAR NOT NULL,
            PRIMARY KEY (request_id),
            CONSTRAINT fk_research_runs_org_id_organizations FOREIGN KEY(org_id, tenant_id)
                REFERENCES organizations (id, tenant_id) ON DELETE RESTRICT,
            FOREIGN KEY(tenant_id, scope_kind, org_id, request_id)
                REFERENCES execution_requests (tenant_id, scope_kind, scope_id, request_id),
            CHECK (scope_kind='org'),
            UNIQUE (tenant_id, org_id, request_id),
            UNIQUE (run_id)
        )
    """)
    op.execute("""
        CREATE TABLE research_attempts (
            attempt_id UUID NOT NULL,
            request_id UUID NOT NULL,
            tenant_id UUID NOT NULL,
            org_id UUID NOT NULL,
            scope_kind VARCHAR NOT NULL,
            path_id UUID NOT NULL,
            provider VARCHAR NOT NULL,
            query_digest VARCHAR NOT NULL,
            month_start DATE NOT NULL,
            credits INTEGER NOT NULL,
            PRIMARY KEY (attempt_id),
            FOREIGN KEY(tenant_id, scope_kind, org_id, attempt_id)
                REFERENCES execution_attempts (tenant_id, scope_kind, scope_id, attempt_id),
            CHECK (scope_kind='org'),
            FOREIGN KEY(tenant_id, org_id, request_id)
                REFERENCES research_runs (tenant_id, org_id, request_id),
            UNIQUE (request_id, path_id, query_digest, provider)
        )
    """)
    op.execute("""
        CREATE INDEX ix_research_attempts_month
                ON research_attempts (tenant_id, org_id, month_start)
    """)
    op.execute("""
        CREATE TABLE research_probes (
            id UUID NOT NULL,
            tenant_id UUID NOT NULL,
            actor_id UUID NOT NULL,
            key_digest VARCHAR NOT NULL,
            plan_digest VARCHAR NOT NULL,
            outcome VARCHAR NOT NULL,
            latency_ms INTEGER,
            created_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL,
            PRIMARY KEY (id),
            UNIQUE (tenant_id, actor_id, key_digest)
        )
    """)
    op.execute("""
        CREATE INDEX ix_research_probe_rate ON research_probes (tenant_id, created_at)
    """)
    quote = op.get_bind().dialect.identifier_preparer.quote
    for name in TABLES:
        for sql in create_policy_sql(quote, table_policy(quote, name)):
            op.execute(sql)
    for sql in enable_sql(quote, TABLES):
        op.execute(sql)


def downgrade():
    op.execute("SET LOCAL app.scope = 'platform'")
    for name in reversed(TABLES):
        op.execute(sa.text("LOCK TABLE " + name + " IN ACCESS EXCLUSIVE MODE"))
        if op.get_bind().scalar(sa.select(sa.literal(1)).select_from(sa.table(name)).limit(1)):
            raise RuntimeError("retain search history")
        op.drop_table(name)
    op.drop_column("tool_request_plans", "search_digest")
