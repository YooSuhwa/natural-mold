"""Expand v1. Destructive downgrade is permitted only before first use."""

import sqlalchemy as sa

from alembic import op
from app.migrations.org_authz_v1.rls_policies import create_policy_sql, enable_sql, table_policy

revision = "i118_execution_contract"
down_revision = "i117_feature_defaults"
branch_labels = None
depends_on = None

TABLES = (
    "execution_budget_periods",
    "execution_company_charges",
    "execution_requests",
    "execution_continuations",
    "execution_effects",
    "execution_participants",
    "execution_attempts",
    "execution_reservations",
    "execution_charge_links",
    "execution_reservation_scopes",
)


def upgrade() -> None:
    op.add_column("conversation_runs", sa.Column("execution_contract_version", sa.Integer()))
    op.add_column("conversation_run_inputs", sa.Column("execution_request_id", sa.Uuid()))
    op.create_index(
        "uq_execution_input", "conversation_run_inputs", ["id", "conversation_id"], unique=True
    )
    op.create_index(
        "uq_execution_conversation", "conversations", ["id", "org_id", "tenant_id"], unique=True
    )
    op.execute("""
        CREATE TABLE execution_budget_periods (
            period_id UUID NOT NULL,
            axis VARCHAR NOT NULL,
            subject_key VARCHAR NOT NULL,
            period_kind VARCHAR NOT NULL,
            period_start TIMESTAMP WITH TIME ZONE NOT NULL,
            lifetime_limit NUMERIC(20, 8),
            period_end TIMESTAMP WITH TIME ZONE,
            currency VARCHAR NOT NULL,
            tenant_id UUID NOT NULL,
            created_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL,
            updated_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL,
            row_version INTEGER DEFAULT '1' NOT NULL,
            PRIMARY KEY (period_id),
            UNIQUE (tenant_id, period_id),
            UNIQUE (tenant_id, axis, subject_key, period_kind, period_start, currency),
            CHECK (currency='USD' AND period_kind IN ('week','month','lifetime')),
            FOREIGN KEY(tenant_id) REFERENCES tenants (id)
        )
    """)
    op.execute("""
        CREATE TABLE execution_company_charges (
            tenant_id UUID NOT NULL,
            event_id UUID NOT NULL,
            occurred_on DATE NOT NULL,
            amount_usd NUMERIC(20, 8) NOT NULL,
            source_kind VARCHAR NOT NULL,
            direction INTEGER NOT NULL,
            posted_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL,
            created_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL,
            updated_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL,
            row_version INTEGER DEFAULT '1' NOT NULL,
            PRIMARY KEY (tenant_id, event_id),
            CHECK (amount_usd>=0 AND direction IN (-1,1)),
            FOREIGN KEY(tenant_id) REFERENCES tenants (id)
        )
    """)
    op.execute("""
        CREATE INDEX ix_execution_company_day ON execution_company_charges (tenant_id,
                occurred_on)
    """)
    op.execute("""
        CREATE TABLE execution_requests (
            request_id UUID NOT NULL,
            source_kind VARCHAR NOT NULL,
            source_id VARCHAR NOT NULL,
            caller_user_id UUID NOT NULL,
            target_id UUID NOT NULL,
            input_id UUID,
            conversation_id UUID,
            revision INTEGER NOT NULL,
            accept_key VARCHAR NOT NULL,
            input_digest VARCHAR NOT NULL,
            digest_key_version VARCHAR NOT NULL,
            config_digest VARCHAR NOT NULL,
            origin_request_id UUID,
            root_run_id UUID,
            accepted_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL,
            deadline TIMESTAMP WITH TIME ZONE NOT NULL,
            timezone VARCHAR NOT NULL,
            contract_version INTEGER DEFAULT '1' NOT NULL,
            state VARCHAR NOT NULL,
            org_id UUID,
            scope_kind VARCHAR NOT NULL,
            scope_id UUID NOT NULL,
            tenant_id UUID NOT NULL,
            created_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL,
            updated_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL,
            row_version INTEGER DEFAULT '1' NOT NULL,
            PRIMARY KEY (request_id),
            CHECK ((scope_kind='org' AND org_id IS NOT NULL AND scope_id=org_id) OR
                (scope_kind='tenant' AND org_id IS NULL AND scope_id=tenant_id)),
            FOREIGN KEY(org_id, tenant_id) REFERENCES organizations (id, tenant_id),
            UNIQUE (tenant_id, scope_kind, scope_id, request_id),
            UNIQUE (tenant_id, scope_kind, scope_id, accept_key),
            UNIQUE (request_id, conversation_id),
            UNIQUE (input_id, revision),
            FOREIGN KEY(tenant_id, scope_kind, scope_id, origin_request_id) REFERENCES
                execution_requests (tenant_id, scope_kind, scope_id, request_id),
            FOREIGN KEY(root_run_id, tenant_id, org_id) REFERENCES conversation_runs (id,
                tenant_id, org_id),
            FOREIGN KEY(input_id, conversation_id) REFERENCES conversation_run_inputs (id,
                conversation_id),
            FOREIGN KEY(conversation_id, org_id, tenant_id) REFERENCES conversations (id, org_id,
                tenant_id),
            CHECK (input_id IS NULL OR conversation_id IS NOT NULL),
            CHECK (org_id IS NOT NULL OR (root_run_id IS NULL AND conversation_id IS NULL)),
            CHECK (revision > 0 AND contract_version=1),
            CHECK (accept_key ~ '^[0-9a-f]{64}$'),
            CHECK (input_digest ~ '^[0-9a-f]{64}$'),
            CHECK (config_digest ~ '^[0-9a-f]{64}$'),
            CHECK (state IN
                ('accepted','running','waiting','succeeded','failed','superseded','expired','canceled')),
            FOREIGN KEY(tenant_id) REFERENCES tenants (id)
        )
    """)
    op.execute("""
        CREATE INDEX ix_execution_expiry ON execution_requests (tenant_id, scope_kind, scope_id,
                state, deadline)
    """)
    op.execute("""
        CREATE TABLE execution_continuations (
            continuation_id UUID NOT NULL,
            request_id UUID NOT NULL,
            wait_kind VARCHAR NOT NULL,
            wait_ref VARCHAR NOT NULL,
            decision_ref VARCHAR NOT NULL,
            target_run_id UUID,
            resumed_run_id UUID,
            input_revision INTEGER NOT NULL,
            consumed_at TIMESTAMP WITH TIME ZONE,
            org_id UUID,
            scope_kind VARCHAR NOT NULL,
            scope_id UUID NOT NULL,
            tenant_id UUID NOT NULL,
            created_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL,
            updated_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL,
            row_version INTEGER DEFAULT '1' NOT NULL,
            PRIMARY KEY (continuation_id),
            CHECK ((scope_kind='org' AND org_id IS NOT NULL AND scope_id=org_id) OR
                (scope_kind='tenant' AND org_id IS NULL AND scope_id=tenant_id)),
            FOREIGN KEY(org_id, tenant_id) REFERENCES organizations (id, tenant_id),
            UNIQUE (tenant_id, scope_kind, scope_id, continuation_id),
            FOREIGN KEY(tenant_id, scope_kind, scope_id, request_id) REFERENCES execution_requests
                (tenant_id, scope_kind, scope_id, request_id),
            UNIQUE (tenant_id, scope_kind, scope_id, wait_kind, wait_ref, decision_ref),
            FOREIGN KEY(target_run_id, tenant_id, org_id) REFERENCES conversation_runs (id,
                tenant_id, org_id),
            FOREIGN KEY(resumed_run_id, tenant_id, org_id) REFERENCES conversation_runs (id,
                tenant_id, org_id),
            CHECK (input_revision > 0 AND (org_id IS NOT NULL OR (target_run_id IS NULL AND
                resumed_run_id IS NULL))),
            FOREIGN KEY(tenant_id) REFERENCES tenants (id)
        )
    """)
    op.execute("""
        CREATE TABLE execution_effects (
            effect_id UUID NOT NULL,
            request_id UUID NOT NULL,
            path_id UUID NOT NULL,
            call_id VARCHAR NOT NULL,
            slot_key VARCHAR NOT NULL,
            effect_kind VARCHAR NOT NULL,
            item_key VARCHAR NOT NULL,
            args_digest VARCHAR NOT NULL,
            plan_digest VARCHAR NOT NULL,
            idempotency_class VARCHAR NOT NULL,
            state VARCHAR NOT NULL,
            provider_ref VARCHAR,
            result_ref VARCHAR,
            org_id UUID,
            scope_kind VARCHAR NOT NULL,
            scope_id UUID NOT NULL,
            tenant_id UUID NOT NULL,
            created_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL,
            updated_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL,
            row_version INTEGER DEFAULT '1' NOT NULL,
            PRIMARY KEY (effect_id),
            CHECK ((scope_kind='org' AND org_id IS NOT NULL AND scope_id=org_id) OR
                (scope_kind='tenant' AND org_id IS NULL AND scope_id=tenant_id)),
            FOREIGN KEY(org_id, tenant_id) REFERENCES organizations (id, tenant_id),
            UNIQUE (tenant_id, scope_kind, scope_id, effect_id),
            FOREIGN KEY(tenant_id, scope_kind, scope_id, request_id) REFERENCES execution_requests
                (tenant_id, scope_kind, scope_id, request_id),
            UNIQUE (tenant_id, scope_kind, scope_id, request_id, path_id, slot_key, effect_kind,
                item_key),
            UNIQUE (tenant_id, scope_kind, scope_id, request_id, path_id, effect_id),
            CHECK (args_digest ~ '^[0-9a-f]{64}$'),
            CHECK (plan_digest ~ '^[0-9a-f]{64}$'),
            CHECK (idempotency_class IN ('read','key','none')),
            CHECK (state IN
                ('planned','claimed','dispatching','completed','auth_rejected','unknown','canceled')),
            FOREIGN KEY(tenant_id) REFERENCES tenants (id)
        )
    """)
    op.execute("""
        CREATE INDEX ix_execution_effect_state ON execution_effects (tenant_id, scope_kind,
                scope_id, state, updated_at)
    """)
    op.execute("""
        CREATE TABLE execution_participants (
            participant_id UUID NOT NULL,
            request_id UUID NOT NULL,
            run_id UUID,
            job_id UUID,
            retired_run_id UUID,
            path_id UUID NOT NULL,
            parent_path_id UUID,
            run_source VARCHAR NOT NULL,
            invoker_type VARCHAR NOT NULL,
            caller_user_id UUID NOT NULL,
            actor_agent_id UUID,
            resource_owner_user_id UUID,
            on_behalf_of_user_id UUID,
            credential_subject_user_id UUID,
            billing_scope VARCHAR NOT NULL,
            policy_version VARCHAR NOT NULL,
            org_id UUID,
            scope_kind VARCHAR NOT NULL,
            scope_id UUID NOT NULL,
            tenant_id UUID NOT NULL,
            created_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL,
            updated_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL,
            row_version INTEGER DEFAULT '1' NOT NULL,
            PRIMARY KEY (participant_id),
            CHECK ((scope_kind='org' AND org_id IS NOT NULL AND scope_id=org_id) OR
                (scope_kind='tenant' AND org_id IS NULL AND scope_id=tenant_id)),
            FOREIGN KEY(org_id, tenant_id) REFERENCES organizations (id, tenant_id),
            UNIQUE (tenant_id, scope_kind, scope_id, participant_id),
            FOREIGN KEY(tenant_id, scope_kind, scope_id, request_id) REFERENCES execution_requests
                (tenant_id, scope_kind, scope_id, request_id),
            FOREIGN KEY(run_id, tenant_id, org_id) REFERENCES conversation_runs (id, tenant_id,
                org_id),
            UNIQUE (tenant_id, scope_kind, scope_id, request_id, path_id, participant_id),
            UNIQUE NULLS NOT DISTINCT (tenant_id, scope_kind, scope_id, request_id, run_id,
                job_id, retired_run_id, path_id),
            UNIQUE (run_id, path_id),
            CHECK (((run_id IS NOT NULL OR retired_run_id IS NOT NULL) <> (job_id IS NOT NULL))
                AND (run_id IS NULL OR retired_run_id IS NULL)),
            CHECK (run_id IS NULL OR (org_id IS NOT NULL AND actor_agent_id IS NOT NULL AND
                resource_owner_user_id IS NOT NULL AND on_behalf_of_user_id IS NOT NULL AND
                credential_subject_user_id IS NOT NULL)),
            FOREIGN KEY(tenant_id) REFERENCES tenants (id)
        )
    """)
    op.execute("""
        CREATE TABLE execution_attempts (
            attempt_id UUID NOT NULL,
            request_id UUID NOT NULL,
            path_id UUID NOT NULL,
            effect_id UUID NOT NULL,
            participant_id UUID NOT NULL,
            attempt_no INTEGER NOT NULL,
            owner_generation INTEGER NOT NULL,
            run_id UUID,
            storage_id VARCHAR,
            spend_event_id UUID,
            started_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL,
            ended_at TIMESTAMP WITH TIME ZONE,
            outcome VARCHAR,
            org_id UUID,
            scope_kind VARCHAR NOT NULL,
            scope_id UUID NOT NULL,
            tenant_id UUID NOT NULL,
            created_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL,
            updated_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL,
            row_version INTEGER DEFAULT '1' NOT NULL,
            PRIMARY KEY (attempt_id),
            CHECK ((scope_kind='org' AND org_id IS NOT NULL AND scope_id=org_id) OR
                (scope_kind='tenant' AND org_id IS NULL AND scope_id=tenant_id)),
            FOREIGN KEY(org_id, tenant_id) REFERENCES organizations (id, tenant_id),
            UNIQUE (tenant_id, scope_kind, scope_id, attempt_id),
            UNIQUE (tenant_id, scope_kind, scope_id, effect_id, attempt_id),
            FOREIGN KEY(tenant_id, scope_kind, scope_id, request_id, path_id, effect_id)
                REFERENCES execution_effects (tenant_id, scope_kind, scope_id, request_id,
                path_id, effect_id),
            FOREIGN KEY(tenant_id, scope_kind, scope_id, request_id, path_id, participant_id)
                REFERENCES execution_participants (tenant_id, scope_kind, scope_id, request_id,
                path_id, participant_id),
            FOREIGN KEY(run_id, tenant_id, org_id) REFERENCES conversation_runs (id, tenant_id,
                org_id),
            FOREIGN KEY(run_id, storage_id) REFERENCES conversation_run_tool_receipts (run_id,
                tool_call_id),
            CHECK (storage_id IS NULL OR (run_id IS NOT NULL AND org_id IS NOT NULL)),
            CHECK (storage_id IS NULL OR spend_event_id IS NULL),
            UNIQUE (tenant_id, spend_event_id),
            FOREIGN KEY(tenant_id, spend_event_id) REFERENCES spend_events (tenant_id, event_id),
            UNIQUE (tenant_id, scope_kind, scope_id, effect_id, attempt_no),
            CHECK (attempt_no > 0 AND owner_generation > 0),
            FOREIGN KEY(tenant_id) REFERENCES tenants (id)
        )
    """)
    op.execute("""
        CREATE UNIQUE INDEX uq_execution_active_attempt ON execution_attempts (effect_id) WHERE
                ended_at IS NULL
    """)
    op.execute("""
        CREATE TABLE execution_reservations (
            reservation_id UUID NOT NULL,
            effect_id UUID NOT NULL,
            quote_id UUID,
            billing_kind VARCHAR NOT NULL,
            provider VARCHAR NOT NULL,
            currency VARCHAR NOT NULL,
            rate_version VARCHAR NOT NULL,
            max_amount NUMERIC(20, 8) NOT NULL,
            actual_amount NUMERIC(20, 8),
            state VARCHAR NOT NULL,
            expires_at TIMESTAMP WITH TIME ZONE,
            reconciliation_ref VARCHAR,
            org_id UUID,
            scope_kind VARCHAR NOT NULL,
            scope_id UUID NOT NULL,
            tenant_id UUID NOT NULL,
            created_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL,
            updated_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL,
            row_version INTEGER DEFAULT '1' NOT NULL,
            PRIMARY KEY (reservation_id),
            CHECK ((scope_kind='org' AND org_id IS NOT NULL AND scope_id=org_id) OR
                (scope_kind='tenant' AND org_id IS NULL AND scope_id=tenant_id)),
            FOREIGN KEY(org_id, tenant_id) REFERENCES organizations (id, tenant_id),
            UNIQUE (tenant_id, scope_kind, scope_id, reservation_id),
            FOREIGN KEY(tenant_id, scope_kind, scope_id, effect_id) REFERENCES execution_effects
                (tenant_id, scope_kind, scope_id, effect_id),
            UNIQUE (tenant_id, scope_kind, scope_id, effect_id),
            UNIQUE (tenant_id, scope_kind, scope_id, reservation_id, effect_id),
            CHECK (max_amount>=0 AND actual_amount>=0 AND currency='USD'),
            CHECK (state IN
                ('reserved','dispatching','confirmed','settled','released','unknown')),
            FOREIGN KEY(tenant_id) REFERENCES tenants (id)
        )
    """)
    op.execute("""
        CREATE INDEX ix_execution_hold_age ON execution_reservations (tenant_id, state,
                updated_at)
    """)
    op.execute("""
        CREATE INDEX ix_execution_hold_expiry ON execution_reservations (tenant_id, state,
                expires_at)
    """)
    op.execute("""
        CREATE TABLE execution_charge_links (
            charge_id UUID NOT NULL,
            reservation_id UUID NOT NULL,
            effect_id UUID NOT NULL,
            attempt_id UUID NOT NULL,
            event_id UUID NOT NULL,
            spend_event_id UUID,
            company_event_id UUID,
            source_key VARCHAR NOT NULL,
            line_key VARCHAR NOT NULL,
            amount NUMERIC(20, 8) NOT NULL,
            ledger_kind VARCHAR NOT NULL,
            occurred_on DATE NOT NULL,
            state VARCHAR NOT NULL,
            correction_of UUID,
            direction INTEGER NOT NULL,
            evidence_ref VARCHAR NOT NULL,
            org_id UUID,
            scope_kind VARCHAR NOT NULL,
            scope_id UUID NOT NULL,
            tenant_id UUID NOT NULL,
            created_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL,
            updated_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL,
            row_version INTEGER DEFAULT '1' NOT NULL,
            PRIMARY KEY (charge_id),
            CHECK ((scope_kind='org' AND org_id IS NOT NULL AND scope_id=org_id) OR
                (scope_kind='tenant' AND org_id IS NULL AND scope_id=tenant_id)),
            FOREIGN KEY(org_id, tenant_id) REFERENCES organizations (id, tenant_id),
            UNIQUE (tenant_id, scope_kind, scope_id, charge_id),
            FOREIGN KEY(tenant_id, scope_kind, scope_id, reservation_id, effect_id) REFERENCES
                execution_reservations (tenant_id, scope_kind, scope_id, reservation_id,
                effect_id),
            FOREIGN KEY(tenant_id, scope_kind, scope_id, effect_id, attempt_id) REFERENCES
                execution_attempts (tenant_id, scope_kind, scope_id, effect_id, attempt_id),
            UNIQUE (tenant_id, event_id, line_key),
            UNIQUE (tenant_id, source_key),
            FOREIGN KEY(tenant_id, scope_kind, scope_id, correction_of) REFERENCES
                execution_charge_links (tenant_id, scope_kind, scope_id, charge_id),
            FOREIGN KEY(tenant_id, spend_event_id) REFERENCES spend_events (tenant_id, event_id),
            FOREIGN KEY(tenant_id, company_event_id) REFERENCES execution_company_charges
                (tenant_id, event_id),
            CHECK (amount>=0 AND direction IN (-1,1) AND (direction=-1)=(correction_of IS NOT
                NULL)),
            CHECK ((spend_event_id IS NOT NULL AND company_event_id IS NULL AND
                ledger_kind='spend' AND spend_event_id=event_id) OR (company_event_id IS NOT NULL
                AND spend_event_id IS NULL AND ledger_kind='company' AND
                company_event_id=event_id)),
            FOREIGN KEY(tenant_id) REFERENCES tenants (id)
        )
    """)
    op.execute("""
        CREATE TABLE execution_reservation_scopes (
            tenant_id UUID NOT NULL,
            reservation_id UUID NOT NULL,
            period_id UUID NOT NULL,
            allocated NUMERIC(20, 8) NOT NULL,
            released NUMERIC(20, 8) NOT NULL,
            org_id UUID,
            scope_kind VARCHAR NOT NULL,
            scope_id UUID NOT NULL,
            created_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL,
            updated_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL,
            row_version INTEGER DEFAULT '1' NOT NULL,
            PRIMARY KEY (tenant_id, reservation_id, period_id),
            CHECK ((scope_kind='org' AND org_id IS NOT NULL AND scope_id=org_id) OR
                (scope_kind='tenant' AND org_id IS NULL AND scope_id=tenant_id)),
            FOREIGN KEY(org_id, tenant_id) REFERENCES organizations (id, tenant_id),
            UNIQUE (tenant_id, scope_kind, scope_id, reservation_id, period_id),
            FOREIGN KEY(tenant_id, scope_kind, scope_id, reservation_id) REFERENCES
                execution_reservations (tenant_id, scope_kind, scope_id, reservation_id),
            FOREIGN KEY(tenant_id, period_id) REFERENCES execution_budget_periods (tenant_id,
                period_id),
            CHECK (released>=0 AND released<=allocated)
        )
    """)
    op.execute("""
        CREATE INDEX ix_execution_period_holds ON execution_reservation_scopes (tenant_id,
                period_id, reservation_id)
    """)

    op.create_foreign_key(
        "fk_input_execution",
        "conversation_run_inputs",
        "execution_requests",
        ["execution_request_id", "conversation_id"],
        ["request_id", "conversation_id"],
        deferrable=True,
        initially="DEFERRED",
    )
    quote = op.get_bind().dialect.identifier_preparer.quote
    for name in TABLES:
        for sql in create_policy_sql(quote, table_policy(quote, name)):
            op.execute(sql)
    op.execute("""
        CREATE FUNCTION require_execution_worker() RETURNS trigger LANGUAGE plpgsql AS $$
        BEGIN
          IF current_setting('app.execution_worker', true) IS DISTINCT FROM '1' THEN
            IF TG_TABLE_NAME = 'conversation_run_inputs' THEN
              IF OLD.execution_request_id IS NOT NULL OR NEW.execution_request_id IS NOT NULL THEN
                RAISE EXCEPTION 'execution_worker_required';
              END IF;
            ELSIF TG_OP = 'INSERT' THEN
              IF NEW.source='resume' AND EXISTS (SELECT 1 FROM conversation_runs
                 WHERE id=NEW.parent_run_id AND execution_contract_version IS NOT NULL)
              THEN RAISE EXCEPTION 'execution_worker_required'; END IF;
            ELSIF OLD.execution_contract_version IS NOT NULL OR
                  NEW.execution_contract_version IS NOT NULL THEN
              RAISE EXCEPTION 'execution_worker_required';
            END IF;
          END IF;
          RETURN NEW;
        END $$""")
    op.execute("""
        CREATE TRIGGER execution_input_guard BEFORE UPDATE ON conversation_run_inputs
        FOR EACH ROW EXECUTE FUNCTION require_execution_worker()""")
    op.execute("""
        CREATE TRIGGER execution_run_guard BEFORE INSERT OR UPDATE ON conversation_runs
        FOR EACH ROW EXECUTE FUNCTION require_execution_worker()""")
    for sql in enable_sql(quote, TABLES):
        op.execute(sql)


def downgrade() -> None:
    op.execute("SET LOCAL app.scope = 'platform'")
    db = op.get_bind()
    # Block producers until both the evidence check and the transactional DDL finish.
    tables = ("conversation_runs", "conversation_run_inputs", *TABLES)
    db.execute(sa.text("LOCK TABLE " + ", ".join(tables) + " IN ACCESS EXCLUSIVE MODE"))
    for name in TABLES:
        if db.scalar(sa.select(sa.literal(1)).select_from(sa.table(name)).limit(1)):
            raise RuntimeError("execution contract evidence must be retained")
    op.execute("DROP TRIGGER execution_run_guard ON conversation_runs")
    op.execute("DROP TRIGGER execution_input_guard ON conversation_run_inputs")
    op.execute("DROP FUNCTION require_execution_worker()")
    op.drop_constraint("fk_input_execution", "conversation_run_inputs", type_="foreignkey")
    op.drop_column("conversation_runs", "execution_contract_version")
    op.drop_column("conversation_run_inputs", "execution_request_id")
    for name in reversed(TABLES):
        op.drop_table(name)
    op.drop_index("uq_execution_input", table_name="conversation_run_inputs")
    op.drop_index("uq_execution_conversation", table_name="conversations")
