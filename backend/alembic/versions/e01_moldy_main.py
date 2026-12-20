"""Private main addresses, context history, work and delivery references."""

import sqlalchemy as sa

from alembic import op
from app.migrations.org_authz_v1.rls_policies import create_policy_sql, enable_sql, table_policy

revision = "e01_moldy_main"
down_revision = "c7118_team_calls"
branch_labels = None
depends_on = None
TABLES = (
    "moldy_requests",
    "moldy_profiles",
    "moldy_work",
    "moldy_contexts",
    "moldy_outbox",
    "moldy_steps",
    "moldy_confirmations",
    "moldy_context_summaries",
    "moldy_decisions",
    "moldy_deliveries",
    "moldy_search_items",
)


def upgrade() -> None:
    op.execute("""
        CREATE TABLE moldy_requests (
            operation VARCHAR NOT NULL,
            request_id UUID NOT NULL,
            request_hash VARCHAR(64) NOT NULL,
            target_id UUID NOT NULL,
            main_generation INTEGER,
            execution_request_id UUID,
            user_id UUID NOT NULL,
            org_id UUID NOT NULL,
            tenant_id UUID NOT NULL,
            id UUID NOT NULL,
            updated_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL,
            created_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL,
            PRIMARY KEY (id),
            CONSTRAINT fk_moldy_requests_org_id_organizations FOREIGN KEY(org_id, tenant_id)
                REFERENCES organizations (id, tenant_id) ON DELETE CASCADE,
            UNIQUE (tenant_id, org_id, user_id, operation, request_id),
            FOREIGN KEY(user_id) REFERENCES users (id) ON DELETE CASCADE
        )
    """)
    op.execute("""
        CREATE TABLE moldy_profiles (
            agent_id UUID NOT NULL,
            main_conversation_id UUID,
            main_generation INTEGER DEFAULT '0' NOT NULL,
            provision_state VARCHAR NOT NULL,
            bundle_version VARCHAR,
            revision INTEGER NOT NULL,
            settings_ref UUID,
            user_id UUID NOT NULL,
            org_id UUID NOT NULL,
            tenant_id UUID NOT NULL,
            id UUID NOT NULL,
            updated_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL,
            created_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL,
            PRIMARY KEY (id),
            CONSTRAINT fk_moldy_profiles_org_id_organizations FOREIGN KEY(org_id, tenant_id)
                REFERENCES organizations (id, tenant_id) ON DELETE CASCADE,
            UNIQUE (tenant_id, org_id, user_id),
            UNIQUE (tenant_id, org_id, user_id, id),
            FOREIGN KEY(agent_id, org_id, tenant_id) REFERENCES agents (id, org_id, tenant_id) ON
                DELETE RESTRICT,
            CHECK (main_generation >= 0 AND revision > 0),
            UNIQUE (agent_id),
            UNIQUE (main_conversation_id),
            FOREIGN KEY(main_conversation_id) REFERENCES conversations (id) ON DELETE RESTRICT,
            FOREIGN KEY(user_id) REFERENCES users (id) ON DELETE CASCADE
        )
    """)
    op.execute("""
        CREATE TABLE moldy_work (
            conversation_id UUID NOT NULL,
            main_generation INTEGER,
            parent_work_id UUID,
            execution_mode VARCHAR NOT NULL,
            instruction_revision INTEGER NOT NULL,
            operation VARCHAR NOT NULL,
            state VARCHAR NOT NULL,
            revision INTEGER NOT NULL,
            read_at TIMESTAMP WITH TIME ZONE,
            user_id UUID NOT NULL,
            org_id UUID NOT NULL,
            tenant_id UUID NOT NULL,
            id UUID NOT NULL,
            updated_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL,
            created_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL,
            PRIMARY KEY (id),
            CONSTRAINT fk_moldy_work_org_id_organizations FOREIGN KEY(org_id, tenant_id)
                REFERENCES organizations (id, tenant_id) ON DELETE CASCADE,
            UNIQUE (tenant_id, org_id, user_id, id),
            FOREIGN KEY(tenant_id, org_id, user_id, parent_work_id) REFERENCES moldy_work
                (tenant_id, org_id, user_id, id) ON DELETE CASCADE,
            CHECK (revision > 0 AND instruction_revision > 0),
            FOREIGN KEY(conversation_id) REFERENCES conversations (id) ON DELETE CASCADE,
            FOREIGN KEY(user_id) REFERENCES users (id) ON DELETE CASCADE
        )
    """)
    op.execute("""
        CREATE INDEX ix_moldy_work_recent ON moldy_work (tenant_id, org_id, user_id, updated_at, id)
    """)
    op.execute("""
        CREATE TABLE moldy_contexts (
            profile_id UUID NOT NULL,
            main_conversation_id UUID NOT NULL,
            execution_conversation_id UUID NOT NULL,
            main_generation INTEGER NOT NULL,
            context_revision INTEGER NOT NULL,
            checkpoint_id VARCHAR(64),
            branch_id VARCHAR,
            active BOOLEAN NOT NULL,
            purpose VARCHAR NOT NULL,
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
            UNIQUE (profile_id, main_generation, context_revision),
            CHECK (main_generation >= 0 AND context_revision > 0),
            CHECK (purpose IN ('main','work','goal')),
            FOREIGN KEY(main_conversation_id) REFERENCES conversations (id) ON DELETE CASCADE,
            UNIQUE (execution_conversation_id),
            FOREIGN KEY(execution_conversation_id) REFERENCES conversations (id) ON DELETE CASCADE,
            FOREIGN KEY(user_id) REFERENCES users (id) ON DELETE CASCADE
        )
    """)
    op.execute("""
        CREATE UNIQUE INDEX uq_moldy_active_main ON moldy_contexts (profile_id, main_generation)
                WHERE active AND purpose = 'main'
    """)
    op.execute("""
        CREATE TABLE moldy_outbox (
            work_id UUID NOT NULL,
            source_ref UUID NOT NULL,
            kind VARCHAR NOT NULL,
            revision INTEGER NOT NULL,
            user_id UUID NOT NULL,
            org_id UUID NOT NULL,
            tenant_id UUID NOT NULL,
            id UUID NOT NULL,
            updated_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL,
            created_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL,
            PRIMARY KEY (id),
            FOREIGN KEY(tenant_id, org_id, user_id, work_id) REFERENCES moldy_work (tenant_id,
                org_id, user_id, id) ON DELETE CASCADE,
            UNIQUE (tenant_id, org_id, user_id, id),
            UNIQUE (work_id, source_ref, kind, revision),
            FOREIGN KEY(user_id) REFERENCES users (id) ON DELETE CASCADE
        )
    """)
    op.execute("""
        CREATE TABLE moldy_steps (
            work_id UUID NOT NULL,
            step_key VARCHAR NOT NULL,
            predecessor_id UUID,
            state VARCHAR NOT NULL,
            args_ref UUID,
            args_hash VARCHAR,
            target_version VARCHAR,
            policy_ref VARCHAR,
            original_run_id UUID,
            independent_job_id UUID,
            source_ref UUID,
            attempt INTEGER NOT NULL,
            error_code VARCHAR,
            next_retry_at TIMESTAMP WITH TIME ZONE,
            user_id UUID NOT NULL,
            org_id UUID NOT NULL,
            tenant_id UUID NOT NULL,
            id UUID NOT NULL,
            updated_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL,
            created_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL,
            PRIMARY KEY (id),
            FOREIGN KEY(tenant_id, org_id, user_id, work_id) REFERENCES moldy_work (tenant_id,
                org_id, user_id, id) ON DELETE CASCADE,
            UNIQUE (tenant_id, org_id, user_id, id),
            UNIQUE (work_id, step_key),
            UNIQUE (independent_job_id),
            FOREIGN KEY(user_id) REFERENCES users (id) ON DELETE CASCADE
        )
    """)
    op.execute("""
        CREATE TABLE moldy_confirmations (
            step_id UUID NOT NULL,
            revision INTEGER NOT NULL,
            target_id UUID NOT NULL,
            change_hash VARCHAR NOT NULL,
            expires_at TIMESTAMP WITH TIME ZONE NOT NULL,
            decision VARCHAR,
            decided_at TIMESTAMP WITH TIME ZONE,
            approval_id UUID,
            user_id UUID NOT NULL,
            org_id UUID NOT NULL,
            tenant_id UUID NOT NULL,
            id UUID NOT NULL,
            updated_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL,
            created_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL,
            PRIMARY KEY (id),
            FOREIGN KEY(tenant_id, org_id, user_id, step_id) REFERENCES moldy_steps (tenant_id,
                org_id, user_id, id) ON DELETE CASCADE,
            UNIQUE (step_id, revision),
            FOREIGN KEY(user_id) REFERENCES users (id) ON DELETE CASCADE
        )
    """)
    op.execute("""
        CREATE TABLE moldy_context_summaries (
            context_id UUID NOT NULL,
            from_seq INTEGER NOT NULL,
            through_seq INTEGER NOT NULL,
            policy_version VARCHAR NOT NULL,
            source_refs JSON NOT NULL,
            payload JSON NOT NULL,
            status VARCHAR NOT NULL,
            revision INTEGER NOT NULL,
            user_id UUID NOT NULL,
            org_id UUID NOT NULL,
            tenant_id UUID NOT NULL,
            id UUID NOT NULL,
            updated_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL,
            created_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL,
            PRIMARY KEY (id),
            FOREIGN KEY(tenant_id, org_id, user_id, context_id) REFERENCES moldy_contexts
                (tenant_id, org_id, user_id, id) ON DELETE CASCADE,
            UNIQUE (context_id, through_seq, policy_version),
            CHECK (from_seq >= 0 AND through_seq >= from_seq AND revision > 0),
            FOREIGN KEY(user_id) REFERENCES users (id) ON DELETE CASCADE
        )
    """)
    op.execute("""
        CREATE UNIQUE INDEX uq_moldy_ready_summary ON moldy_context_summaries (context_id) WHERE
                status = 'ready'
    """)
    op.execute("""
        CREATE TABLE moldy_decisions (
            context_id UUID NOT NULL,
            decision_id UUID NOT NULL,
            revision INTEGER NOT NULL,
            topic VARCHAR NOT NULL,
            source_message_id VARCHAR NOT NULL,
            work_id UUID,
            effective_at TIMESTAMP WITH TIME ZONE NOT NULL,
            supersedes UUID,
            status VARCHAR NOT NULL,
            user_id UUID NOT NULL,
            org_id UUID NOT NULL,
            tenant_id UUID NOT NULL,
            id UUID NOT NULL,
            updated_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL,
            created_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL,
            PRIMARY KEY (id),
            FOREIGN KEY(tenant_id, org_id, user_id, context_id) REFERENCES moldy_contexts
                (tenant_id, org_id, user_id, id) ON DELETE CASCADE,
            UNIQUE (decision_id, revision),
            FOREIGN KEY(user_id) REFERENCES users (id) ON DELETE CASCADE
        )
    """)
    op.execute("""
        CREATE UNIQUE INDEX uq_moldy_current_decision ON moldy_decisions (decision_id) WHERE
                status = 'current'
    """)
    op.execute("""
        CREATE TABLE moldy_deliveries (
            event_id UUID NOT NULL,
            destination_ref UUID NOT NULL,
            state VARCHAR NOT NULL,
            attempt INTEGER NOT NULL,
            next_retry_at TIMESTAMP WITH TIME ZONE,
            receipt UUID,
            read_at TIMESTAMP WITH TIME ZONE,
            user_id UUID NOT NULL,
            org_id UUID NOT NULL,
            tenant_id UUID NOT NULL,
            id UUID NOT NULL,
            updated_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL,
            created_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL,
            PRIMARY KEY (id),
            FOREIGN KEY(tenant_id, org_id, user_id, event_id) REFERENCES moldy_outbox (tenant_id,
                org_id, user_id, id) ON DELETE CASCADE,
            UNIQUE (event_id, destination_ref),
            FOREIGN KEY(user_id) REFERENCES users (id) ON DELETE CASCADE
        )
    """)
    op.execute("""
        CREATE INDEX ix_moldy_delivery_due ON moldy_deliveries (state, next_retry_at)
    """)
    op.execute("""
        CREATE TABLE moldy_search_items (
            context_id UUID NOT NULL,
            source_type VARCHAR NOT NULL,
            source_id VARCHAR NOT NULL,
            version INTEGER NOT NULL,
            seq INTEGER NOT NULL,
            parent_ref VARCHAR,
            normalized_text VARCHAR NOT NULL,
            indexed_at TIMESTAMP WITH TIME ZONE NOT NULL,
            user_id UUID NOT NULL,
            org_id UUID NOT NULL,
            tenant_id UUID NOT NULL,
            id UUID NOT NULL,
            updated_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL,
            created_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL,
            PRIMARY KEY (id),
            FOREIGN KEY(tenant_id, org_id, user_id, context_id) REFERENCES moldy_contexts
                (tenant_id, org_id, user_id, id) ON DELETE CASCADE,
            UNIQUE (context_id, source_type, source_id, version),
            FOREIGN KEY(user_id) REFERENCES users (id) ON DELETE CASCADE
        )
    """)
    op.execute("""
        CREATE INDEX ix_moldy_search_sequence ON moldy_search_items (context_id, seq)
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
            raise RuntimeError("Retain existing Moldy addresses and work history")
    for name in reversed(TABLES):
        op.drop_table(name)
