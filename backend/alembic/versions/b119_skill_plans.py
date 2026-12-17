"""B: skill plan evidence. Only empty installations may remove it."""

import sqlalchemy as sa

from alembic import op
from app.migrations.org_authz_v1.rls_policies import create_policy_sql, enable_sql, table_policy

revision = "b119_skill_plans"
down_revision = "i118_execution_contract"
branch_labels = None
depends_on = None
TABLES = (
    "skill_execution_profiles",
    "skill_policy_snapshots",
    "agent_approval_overrides",
    "skill_execution_plans",
    "skill_image_batches",
    "skill_image_items",
    "skill_plan_runs",
    "skill_cost_reservations",
    "skill_approval_actions",
)


def upgrade() -> None:

    op.execute("""
        CREATE TABLE skill_execution_profiles (
        profile_id UUID NOT NULL,
        source_item_id UUID NOT NULL,
        source_version_id UUID NOT NULL,
        distribution_sha256 VARCHAR NOT NULL,
        installed_sha256 VARCHAR NOT NULL,
        hash_version INTEGER NOT NULL,
        spec JSON NOT NULL,
        state VARCHAR NOT NULL,
        created_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL,
        PRIMARY KEY (profile_id),
        UNIQUE (source_version_id, installed_sha256, hash_version),
        CHECK (distribution_sha256 ~ '^[0-9a-f]{64}$'),
        CHECK (installed_sha256 ~ '^[0-9a-f]{64}$'),
        CHECK (state IN ('active','retired') AND hash_version>0)
        )
    """)
    op.execute("""
        CREATE TABLE skill_policy_snapshots (
        snapshot_id UUID NOT NULL,
        agent_id UUID NOT NULL,
        policy_version VARCHAR NOT NULL,
        origin VARCHAR NOT NULL,
        rules_digest VARCHAR NOT NULL,
        permissions_digest VARCHAR NOT NULL,
        user_id UUID NOT NULL,
        conversation_id UUID NOT NULL,
        tenant_id UUID NOT NULL,
        org_id UUID NOT NULL,
        created_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL,
        updated_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL,
        PRIMARY KEY (snapshot_id),
        UNIQUE (tenant_id, org_id, user_id, conversation_id, snapshot_id),
        UNIQUE (tenant_id, org_id, user_id, conversation_id, policy_version),
        CHECK (rules_digest ~ '^[0-9a-f]{64}$'),
        CHECK (permissions_digest ~ '^[0-9a-f]{64}$'),
        CHECK (origin IN ('default','explicit','legacy_unknown'))
        )
    """)
    op.execute("""
        CREATE TABLE agent_approval_overrides (
        tenant_id UUID NOT NULL,
        org_id UUID NOT NULL,
        agent_id UUID NOT NULL,
        revision INTEGER NOT NULL,
        changes JSON NOT NULL,
        created_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL,
        updated_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL,
        PRIMARY KEY (tenant_id, org_id, agent_id),
        CHECK (revision>0),
        FOREIGN KEY(agent_id, org_id, tenant_id) REFERENCES agents (id, org_id, tenant_id) ON
        DELETE CASCADE,
        FOREIGN KEY(org_id, tenant_id) REFERENCES organizations (id, tenant_id)
        )
    """)
    op.execute("""
        CREATE TABLE skill_execution_plans (
        plan_id UUID NOT NULL,
        scope_kind VARCHAR NOT NULL,
        request_id UUID NOT NULL,
        path_id UUID NOT NULL,
        root_run_id UUID,
        slot VARCHAR NOT NULL,
        call_id VARCHAR NOT NULL,
        snapshot_id UUID NOT NULL,
        profile_id UUID,
        plan JSON NOT NULL,
        plan_digest VARCHAR NOT NULL,
        decision VARCHAR NOT NULL,
        reasons JSON NOT NULL,
        state VARCHAR NOT NULL,
        expires_at TIMESTAMP WITH TIME ZONE NOT NULL,
        user_id UUID NOT NULL,
        conversation_id UUID NOT NULL,
        tenant_id UUID NOT NULL,
        org_id UUID NOT NULL,
        created_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL,
        updated_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL,
        PRIMARY KEY (plan_id),
        UNIQUE (tenant_id, org_id, user_id, conversation_id, plan_id),
        UNIQUE (request_id, path_id, slot),
        UNIQUE (request_id, path_id, call_id),
        FOREIGN KEY(tenant_id, org_id, user_id, conversation_id, snapshot_id) REFERENCES
        skill_policy_snapshots (tenant_id, org_id, user_id, conversation_id, snapshot_id),
        FOREIGN KEY(root_run_id, tenant_id, org_id) REFERENCES conversation_runs (id, tenant_id,
        org_id),
        FOREIGN KEY(root_run_id, conversation_id) REFERENCES conversation_runs (id,
        conversation_id),
        CHECK (scope_kind='org'),
        FOREIGN KEY(tenant_id, scope_kind, org_id, request_id) REFERENCES execution_requests
        (tenant_id, scope_kind, scope_id, request_id),
        CHECK (plan_digest ~ '^[0-9a-f]{64}$'),
        CHECK (decision IN ('AUTO','BLOCK','ASK','CONNECT')),
        CHECK (state IN
        ('waiting','approved','rejected','blocked','expired','canceled','dispatching','completed','unknown','failed')),
        FOREIGN KEY(profile_id) REFERENCES skill_execution_profiles (profile_id)
        )
    """)
    op.execute("""
        CREATE TABLE skill_image_batches (
        batch_id UUID NOT NULL,
        scope_kind VARCHAR NOT NULL,
        request_id UUID NOT NULL,
        path_id UUID NOT NULL,
        maximum NUMERIC(20, 8) NOT NULL,
        currency VARCHAR NOT NULL,
        rate_version VARCHAR NOT NULL,
        expires_at TIMESTAMP WITH TIME ZONE NOT NULL,
        consent VARCHAR,
        state VARCHAR NOT NULL,
        user_id UUID NOT NULL,
        conversation_id UUID NOT NULL,
        tenant_id UUID NOT NULL,
        org_id UUID NOT NULL,
        created_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL,
        updated_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL,
        PRIMARY KEY (batch_id),
        UNIQUE (tenant_id, org_id, user_id, conversation_id, batch_id),
        CHECK (scope_kind='org'),
        FOREIGN KEY(tenant_id, scope_kind, org_id, request_id) REFERENCES execution_requests
        (tenant_id, scope_kind, scope_id, request_id),
        CHECK (currency='USD' AND maximum>0),
        CHECK (state IN ('prepared','waiting','approved','closed','canceled'))
        )
    """)
    op.execute("""
        CREATE UNIQUE INDEX uq_skill_batch_prepared ON skill_image_batches (request_id, path_id)
        WHERE state='prepared'
    """)
    op.execute("""
        CREATE TABLE skill_image_items (
        item_id UUID NOT NULL,
        batch_id UUID NOT NULL,
        position INTEGER NOT NULL,
        fingerprint VARCHAR NOT NULL,
        preview VARCHAR NOT NULL,
        maximum NUMERIC(20, 8) NOT NULL,
        plan_id UUID,
        state VARCHAR NOT NULL,
        user_id UUID NOT NULL,
        conversation_id UUID NOT NULL,
        tenant_id UUID NOT NULL,
        org_id UUID NOT NULL,
        created_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL,
        updated_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL,
        PRIMARY KEY (item_id),
        UNIQUE (tenant_id, org_id, item_id),
        UNIQUE (batch_id, position),
        UNIQUE (plan_id),
        FOREIGN KEY(tenant_id, org_id, user_id, conversation_id, batch_id) REFERENCES
        skill_image_batches (tenant_id, org_id, user_id, conversation_id, batch_id),
        FOREIGN KEY(tenant_id, org_id, user_id, conversation_id, plan_id) REFERENCES
        skill_execution_plans (tenant_id, org_id, user_id, conversation_id, plan_id),
        CHECK (position IN (0,1) AND maximum>0),
        CHECK (state IN ('unused','bound','sent','canceled')),
        CHECK (fingerprint ~ '^[0-9a-f]{64}$')
        )
    """)
    op.execute("""
        CREATE TABLE skill_plan_runs (
        run_id UUID NOT NULL,
        plan_id UUID NOT NULL,
        call_id VARCHAR NOT NULL,
        user_id UUID NOT NULL,
        conversation_id UUID NOT NULL,
        tenant_id UUID NOT NULL,
        org_id UUID NOT NULL,
        created_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL,
        updated_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL,
        PRIMARY KEY (run_id, plan_id),
        FOREIGN KEY(tenant_id, org_id, user_id, conversation_id, plan_id) REFERENCES
        skill_execution_plans (tenant_id, org_id, user_id, conversation_id, plan_id),
        FOREIGN KEY(run_id, tenant_id, org_id) REFERENCES conversation_runs (id, tenant_id,
        org_id),
        FOREIGN KEY(run_id, conversation_id) REFERENCES conversation_runs (id, conversation_id),
        UNIQUE (run_id, call_id)
        )
    """)
    op.execute("""
        CREATE TABLE skill_cost_reservations (
        scope_kind VARCHAR NOT NULL,
        item_id UUID NOT NULL,
        effect_id UUID NOT NULL,
        reservation_id UUID NOT NULL,
        provider VARCHAR NOT NULL,
        receipt VARCHAR,
        tenant_id UUID NOT NULL,
        org_id UUID NOT NULL,
        created_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL,
        updated_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL,
        PRIMARY KEY (item_id),
        UNIQUE (provider, receipt),
        CHECK (scope_kind='org'),
        FOREIGN KEY(tenant_id, org_id, item_id) REFERENCES skill_image_items (tenant_id, org_id,
        item_id),
        FOREIGN KEY(tenant_id, scope_kind, org_id, reservation_id, effect_id) REFERENCES
        execution_reservations (tenant_id, scope_kind, scope_id, reservation_id, effect_id),
        UNIQUE (effect_id),
        UNIQUE (reservation_id)
        )
    """)
    op.execute("""
        CREATE TABLE skill_approval_actions (
        approval_id UUID NOT NULL,
        position INTEGER NOT NULL,
        plan_id UUID NOT NULL,
        plan_digest VARCHAR NOT NULL,
        user_id UUID NOT NULL,
        conversation_id UUID NOT NULL,
        tenant_id UUID NOT NULL,
        org_id UUID NOT NULL,
        created_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL,
        updated_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL,
        PRIMARY KEY (approval_id, position),
        FOREIGN KEY(tenant_id, org_id, user_id, conversation_id, plan_id) REFERENCES
        skill_execution_plans (tenant_id, org_id, user_id, conversation_id, plan_id),
        UNIQUE (approval_id, plan_id),
        CHECK (position>=0),
        CHECK (plan_digest ~ '^[0-9a-f]{64}$'),
        FOREIGN KEY(approval_id) REFERENCES approval_requests (id)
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
            raise RuntimeError("skill plan evidence must be retained")
    for name in reversed(TABLES):
        op.drop_table(name)
