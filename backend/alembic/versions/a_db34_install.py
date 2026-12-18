"""Pin installer and skill dependency paths."""

import sqlalchemy as sa

from alembic import op
from app.migrations.org_authz_v1.rls_policies import create_policy_sql, enable_sql, table_policy

revision = "a_db34_install"
down_revision = "a_db34_search"
branch_labels = None
depends_on = None
TABLES = ("skill_tool_requirements", "installation_plans", "installation_dependencies")


def upgrade():
    op.execute("""
        CREATE TABLE skill_tool_requirements (
            skill_revision_id UUID NOT NULL,
            logical_key VARCHAR NOT NULL,
            tenant_id UUID NOT NULL,
            org_id UUID NOT NULL,
            kind VARCHAR NOT NULL,
            target_id UUID NOT NULL,
            definition_digest VARCHAR NOT NULL,
            required BOOLEAN NOT NULL,
            exposure VARCHAR NOT NULL,
            operations JSON NOT NULL,
            PRIMARY KEY (skill_revision_id, logical_key),
            CONSTRAINT fk_skill_tool_requirements_org_id_organizations
                FOREIGN KEY(org_id, tenant_id)
                REFERENCES organizations (id, tenant_id) ON DELETE RESTRICT,
            FOREIGN KEY(skill_revision_id) REFERENCES skill_revisions (id) ON DELETE CASCADE
        )
    """)
    op.execute("""
        CREATE TABLE installation_plans (
            plan_id UUID NOT NULL,
            tenant_id UUID NOT NULL,
            org_id UUID NOT NULL,
            actor_id UUID NOT NULL,
            client_request_id UUID NOT NULL,
            item_id UUID NOT NULL,
            version_id UUID NOT NULL,
            previous_id UUID,
            plan_digest VARCHAR NOT NULL,
            confirmation_digest VARCHAR,
            expires_at TIMESTAMP WITH TIME ZONE NOT NULL,
            marketplace_installation_id UUID,
            PRIMARY KEY (plan_id),
            CONSTRAINT fk_installation_plans_org_id_organizations
                FOREIGN KEY(org_id, tenant_id)
                REFERENCES organizations (id, tenant_id) ON DELETE RESTRICT,
            UNIQUE (tenant_id, org_id, actor_id, client_request_id),
            UNIQUE (tenant_id, org_id, plan_id)
        )
    """)
    op.execute("""
        CREATE TABLE installation_dependencies (
            plan_id UUID NOT NULL,
            path VARCHAR NOT NULL,
            logical_key VARCHAR NOT NULL,
            manifest_version INTEGER NOT NULL,
            marketplace_installation_id UUID,
            tenant_id UUID NOT NULL,
            org_id UUID NOT NULL,
            kind VARCHAR NOT NULL,
            required BOOLEAN NOT NULL,
            version VARCHAR NOT NULL,
            status VARCHAR NOT NULL,
            operations JSON NOT NULL,
            target_id UUID,
            inspection_id UUID,
            version_pin VARCHAR,
            intake_id UUID,
            installation_id UUID,
            skill_revision_id UUID,
            connection_id UUID,
            connection_revision VARCHAR,
            report_digest VARCHAR,
            decision_digest VARCHAR,
            reused BOOLEAN NOT NULL,
            PRIMARY KEY (plan_id, path, logical_key),
            FOREIGN KEY(tenant_id, org_id, plan_id)
                REFERENCES installation_plans (tenant_id, org_id, plan_id) ON DELETE CASCADE,
            UNIQUE (marketplace_installation_id, manifest_version, path, logical_key)
        )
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
            raise RuntimeError("retain dependency history")
        op.drop_table(name)
