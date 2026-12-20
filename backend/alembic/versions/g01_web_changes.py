"""Keep the original turn pin and append owner-scoped mutation receipts."""

import sqlalchemy as sa

from alembic import op
from app.migrations.org_authz_v1.rls_policies import create_policy_sql, enable_sql, table_policy

revision = "g01_web_changes"
down_revision = "e01_moldy_main"
branch_labels = None
depends_on = None
RECEIPTS = "web_change_receipts"
INPUTS = "conversation_run_inputs"
STEERS = "conversation_run_steers"


def upgrade() -> None:
    op.execute("""
        CREATE TABLE web_change_receipts (
            tenant_id UUID NOT NULL, org_id UUID NOT NULL, user_id UUID NOT NULL,
            conversation_id UUID NOT NULL, action_id UUID NOT NULL,
            operation VARCHAR(16) NOT NULL, input_id UUID, revision INTEGER,
            target_run_id UUID, steer_id UUID, request_digest VARCHAR(64) NOT NULL,
            digest_version VARCHAR(40) NOT NULL, value_digest VARCHAR(64) NOT NULL,
            branch_digest VARCHAR(64) NOT NULL, source_version VARCHAR(64),
            target_version VARCHAR(64), policy_version VARCHAR(64) NOT NULL,
            detector_version VARCHAR(128) NOT NULL, outcome VARCHAR(16) NOT NULL,
            created_at TIMESTAMP WITHOUT TIME ZONE NOT NULL,
            PRIMARY KEY (conversation_id, action_id),
            CONSTRAINT ck_web_change_op CHECK (
                operation IN ('queue_edit','apply','promote','steer')),
            FOREIGN KEY (conversation_id) REFERENCES conversations(id) ON DELETE CASCADE,
            FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE,
            CONSTRAINT fk_web_change_receipts_tenant
                FOREIGN KEY (tenant_id) REFERENCES tenants(id) ON DELETE RESTRICT,
            CONSTRAINT fk_web_change_receipts_org_tenant FOREIGN KEY (org_id,tenant_id)
                REFERENCES organizations(id,tenant_id) ON DELETE RESTRICT
        )
    """)
    op.create_index("ix_web_change_input", RECEIPTS, ["input_id", "revision"])
    op.create_index("ix_web_change_steer", RECEIPTS, ["steer_id"], unique=True)
    quote = op.get_bind().dialect.identifier_preparer.quote
    for sql in create_policy_sql(quote, table_policy(quote, RECEIPTS)):
        op.execute(sql)
    for sql in enable_sql(quote, [RECEIPTS]):
        op.execute(sql)
    for name in (INPUTS, STEERS):
        op.add_column(name, sa.Column("web_change_id", sa.Uuid(), nullable=True))
    op.execute("""
        CREATE FUNCTION require_web_change_worker() RETURNS trigger LANGUAGE plpgsql AS $$
        BEGIN
            IF current_setting('app.web_change_worker', true) IS DISTINCT FROM '1' THEN
                RAISE EXCEPTION 'web change verification required';
            END IF;
            RETURN NEW;
        END $$
    """)
    op.execute("""
        CREATE TRIGGER verify_web_queue_claim BEFORE UPDATE OF status ON conversation_run_inputs
        FOR EACH ROW WHEN (OLD.web_change_id IS NOT NULL AND OLD.status = 'pending'
                          AND NEW.status = 'claimed')
        EXECUTE FUNCTION require_web_change_worker()
    """)
    op.execute("""
        CREATE TRIGGER verify_web_steer_claim
        BEFORE UPDATE OF delivery_started_at ON conversation_run_steers
        FOR EACH ROW WHEN (OLD.web_change_id IS NOT NULL AND OLD.delivery_started_at IS NULL
                          AND NEW.delivery_started_at IS NOT NULL)
        EXECUTE FUNCTION require_web_change_worker()
    """)


def downgrade() -> None:
    op.execute("SET LOCAL app.scope = 'platform'")
    op.execute("""LOCK TABLE conversation_run_inputs, conversation_run_steers,
               web_change_receipts IN ACCESS EXCLUSIVE MODE""")
    if op.get_bind().scalar(
        sa.text("""SELECT EXISTS(SELECT FROM web_change_receipts)
        OR EXISTS(SELECT FROM conversation_run_inputs WHERE web_change_id IS NOT NULL)
        OR EXISTS(SELECT FROM conversation_run_steers WHERE web_change_id IS NOT NULL)""")
    ):
        raise RuntimeError("Retain protected web change receipts")
    op.execute("DROP TRIGGER verify_web_queue_claim ON conversation_run_inputs")
    op.execute("DROP TRIGGER verify_web_steer_claim ON conversation_run_steers")
    op.execute("DROP FUNCTION require_web_change_worker()")
    for name in (INPUTS, STEERS):
        op.drop_column(name, "web_change_id")
    op.drop_table(RECEIPTS)
