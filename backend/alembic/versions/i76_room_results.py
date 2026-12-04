"""Pin final Room assistant text to its physical source and immutable publication scope."""

import sqlalchemy as sa

from alembic import op
from app.config import settings
from app.migrations.org_authz_v1.rls_activation import app_role
from app.migrations.org_authz_v1.rls_policies import TablePolicy, create_policy_sql, enable_sql
from app.migrations.sqlite_batch import preserve_sqlite_triggers

revision = "i76_room_results"
down_revision = "i75_room_metadata"
branch_labels = None
depends_on = None

_TABLE = "room_assignment_results"
_ATTEMPTS = ("room_assignments", "room_assignment_runs")
_ELIGIBILITY = "room_output_public_eligible"
_FROZEN = (
    "id",
    "room_id",
    "org_id",
    "tenant_id",
    "request_id",
    "assignment_id",
    "run_id",
    "conversation_id",
    "trace_id",
    "trace_message_key",
    "ordinal",
    "frame",
    "version",
    "body",
    "source_policy_version",
    "policy_version",
    "policy_semantic_digest",
    "detector_version",
    "was_room_safe",
    "created_at",
)


def _guard(table: str, name: str, condition: str) -> None:
    trigger = f"CREATE TRIGGER {name} BEFORE UPDATE ON {table} FOR EACH ROW "
    if op.get_bind().dialect.name == "postgresql":
        op.execute(
            trigger + f"WHEN ({condition}) EXECUTE FUNCTION moldy_immutable_room_execution()"
        )
    elif op.get_bind().dialect.name == "sqlite":
        op.execute(
            trigger + f"WHEN {condition} BEGIN SELECT RAISE(ABORT, 'Room result is immutable'); END"
        )


def _protect_result() -> None:
    changed = " OR ".join(f"NEW.{col} IS DISTINCT FROM OLD.{col}" for col in _FROZEN)
    changed += (
        " OR (OLD.approved_receipt_id IS NOT NULL AND "
        "(NEW.approved_receipt_id IS DISTINCT FROM OLD.approved_receipt_id OR "
        "NEW.approved_body IS DISTINCT FROM OLD.approved_body OR "
        "NEW.approved_policy_version IS DISTINCT FROM OLD.approved_policy_version))"
    )
    _guard(_TABLE, "ck_room_result_immutable", changed)
    for table in _ATTEMPTS:
        _guard(
            table,
            f"ck_{table}_public_eligibility",
            f"NEW.{_ELIGIBILITY} IS DISTINCT FROM OLD.{_ELIGIBILITY}",
        )
    if op.get_bind().dialect.name != "postgresql":
        return
    # Validate deferred command receipts in the same commit. Only the original requester
    # can release a restricted preview, even when another actor can manage the room.
    db = op.get_bind()
    schema = db.dialect.identifier_preparer.quote_identifier(
        db.execute(sa.text("SELECT current_schema()")).scalar_one()
    )
    op.execute(f"""
        CREATE FUNCTION moldy_check_result_release() RETURNS trigger
        LANGUAGE plpgsql SECURITY INVOKER SET search_path = pg_catalog, {schema}, pg_temp AS $fn$
        BEGIN
            IF NEW.was_room_safe AND NOT EXISTS (
                SELECT 1 FROM room_assignment_runs p
                JOIN room_assignments a ON a.id = p.assignment_id
                WHERE p.run_id = NEW.run_id AND p.assignment_id = NEW.assignment_id
                    AND p.room_output_public_eligible AND a.room_output_public_eligible
                    AND a.identity_mode = 'fixed'
            ) THEN
                RAISE EXCEPTION USING ERRCODE='23514', CONSTRAINT=TG_NAME,
                    MESSAGE='Direct Room publication requires eligible admissions';
            END IF;
            IF NEW.approved_receipt_id IS NOT NULL AND NOT EXISTS (
                SELECT 1 FROM room_command_receipts c JOIN room_requests r ON r.id = NEW.request_id
                WHERE c.id = NEW.approved_receipt_id AND c.room_id = NEW.room_id
                    AND c.operation = 'room_publish' AND c.actor_user_id = r.requester_user_id
                    AND c.member_period_id = r.member_period_id
            ) THEN
                RAISE EXCEPTION USING ERRCODE='23514', CONSTRAINT=TG_NAME,
                    MESSAGE='Room result approval requires its requester publication receipt';
            END IF;
            RETURN NULL;
        END $fn$
    """)
    op.execute(
        f"CREATE CONSTRAINT TRIGGER ck_room_result_release AFTER INSERT OR UPDATE ON {_TABLE} "
        "DEFERRABLE INITIALLY DEFERRED FOR EACH ROW EXECUTE FUNCTION moldy_check_result_release()"
    )


def _install_policy() -> None:
    db = op.get_bind()
    if db.dialect.name != "postgresql":
        return
    quote = db.dialect.identifier_preparer.quote
    company = "nullif(current_setting('app.tenant_id', true), '')::uuid"
    match = (
        "(current_setting('app.scope', true) = 'platform') "
        f"OR ({company} IS NOT NULL AND tenant_id = {company})"
    )
    for statement in create_policy_sql(quote, TablePolicy(_TABLE, match, match)):
        op.execute(sa.text(statement))
    if role := app_role(db):
        op.execute(
            sa.text(f"GRANT SELECT, INSERT, UPDATE, DELETE ON {quote(_TABLE)} TO {quote(role)}")
        )
    if settings.db_rls_enabled:
        for statement in enable_sql(quote, (_TABLE,)):
            op.execute(sa.text(statement))


def upgrade() -> None:
    for table in _ATTEMPTS:
        op.add_column(
            table, sa.Column(_ELIGIBILITY, sa.Boolean(), nullable=False, server_default=sa.false())
        )
    op.create_index(
        "uq_room_result_trace_scope",
        "message_events",
        ["id", "conversation_id", "assistant_msg_id"],
        unique=True,
    )
    op.create_table(
        _TABLE,
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("room_id", sa.Uuid(), nullable=False),
        sa.Column("org_id", sa.Uuid(), nullable=False),
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        sa.Column("request_id", sa.Uuid(), nullable=False),
        sa.Column("assignment_id", sa.Uuid(), nullable=False),
        sa.Column("run_id", sa.Uuid(), nullable=False),
        sa.Column("conversation_id", sa.Uuid(), nullable=False),
        sa.Column("trace_id", sa.Uuid(), nullable=False),
        sa.Column("trace_message_key", sa.String(64), nullable=False),
        sa.Column("ordinal", sa.BigInteger(), nullable=False),
        sa.Column("frame", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("version", sa.Integer(), nullable=False, server_default="1"),
        sa.Column("body", sa.Text(), nullable=False),
        sa.Column("source_policy_version", sa.String(64), nullable=False),
        sa.Column("policy_version", sa.String(64), nullable=False),
        sa.Column("policy_semantic_digest", sa.String(64), nullable=False),
        sa.Column("detector_version", sa.String(128), nullable=False),
        sa.Column("was_room_safe", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("approved_receipt_id", sa.Uuid()),
        sa.Column("approved_body", sa.Text()),
        sa.Column("approved_policy_version", sa.String(64)),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()
        ),
        sa.ForeignKeyConstraint(
            ["room_id", "org_id", "tenant_id"],
            ["rooms.id", "rooms.org_id", "rooms.tenant_id"],
            name="fk_room_assignment_results_room_scope",
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["assignment_id", "room_id", "request_id"],
            ["room_assignments.id", "room_assignments.room_id", "room_assignments.request_id"],
            name="fk_room_result_assignment",
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["assignment_id", "run_id", "conversation_id"],
            [
                "room_assignment_runs.assignment_id",
                "room_assignment_runs.run_id",
                "room_assignment_runs.conversation_id",
            ],
            name="fk_room_result_run",
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["trace_id", "conversation_id", "trace_message_key"],
            [
                "message_events.id",
                "message_events.conversation_id",
                "message_events.assistant_msg_id",
            ],
            name="fk_room_result_trace",
            deferrable=True,
            initially="DEFERRED",
        ),
        sa.ForeignKeyConstraint(
            ["room_id", "approved_receipt_id"],
            ["room_command_receipts.room_id", "room_command_receipts.id"],
            name="fk_room_result_receipt",
            deferrable=True,
            initially="DEFERRED",
        ),
        sa.CheckConstraint(
            "version = 1 AND ordinal > 0 AND frame >= 0", name="ck_room_result_version"
        ),
        sa.CheckConstraint(
            "(approved_receipt_id IS NULL AND approved_body IS NULL AND "
            "approved_policy_version IS NULL) OR (approved_receipt_id IS NOT NULL AND "
            "approved_body IS NOT NULL AND length(approved_body) > 0 AND "
            "approved_policy_version IS NOT NULL AND length(approved_policy_version) > 0)",
            name="ck_room_result_approved_copy",
        ),
        sa.CheckConstraint(
            "replace(trace_message_key, '-', '') = replace(CAST(run_id AS VARCHAR(36)), '-', '')",
            name="ck_room_result_trace_run",
        ),
        sa.CheckConstraint(
            "length(body) > 0 AND length(policy_version) > 0 AND "
            "length(source_policy_version) > 0 AND length(policy_semantic_digest) = 64 AND "
            "length(detector_version) > 0",
            name="ck_room_result_admission",
        ),
        sa.UniqueConstraint("room_id", "id", name="uq_room_result_scope"),
        sa.UniqueConstraint("run_id", name="uq_room_result_run"),
        sa.UniqueConstraint("approved_receipt_id", name="uq_room_result_receipt"),
    )
    op.create_index("ix_room_result_attempt", _TABLE, ["room_id", "assignment_id"])
    with preserve_sqlite_triggers(op.get_bind()), op.batch_alter_table("room_messages") as batch:
        batch.add_column(sa.Column("reply_to_result_id", sa.Uuid()))
        batch.create_check_constraint(
            "ck_room_message_reply_target",
            "reply_to_result_id IS NULL OR reply_to_message_id IS NULL",
        )
        batch.create_foreign_key(
            "fk_room_message_result_reply",
            _TABLE,
            ["room_id", "reply_to_result_id"],
            ["room_id", "id"],
            deferrable=True,
            initially="DEFERRED",
        )
    _protect_result()
    _install_policy()


def downgrade() -> None:
    db = op.get_bind()
    if db.dialect.name == "postgresql":
        op.execute("SET LOCAL row_security = off")
        op.execute(
            sa.text(
                f"LOCK TABLE {_TABLE}, room_assignments, room_assignment_runs, room_messages "
                "IN ACCESS EXCLUSIVE MODE"
            )
        )
    if db.scalar(
        sa.text(
            f"SELECT EXISTS (SELECT 1 FROM {_TABLE}) OR "
            f"EXISTS (SELECT 1 FROM room_assignments WHERE {_ELIGIBILITY}) OR "
            f"EXISTS (SELECT 1 FROM room_assignment_runs WHERE {_ELIGIBILITY})"
        )
    ):
        raise RuntimeError(
            "Retain protected Room results and admissions before downgrading i76_room_results"
        )
    with preserve_sqlite_triggers(op.get_bind()), op.batch_alter_table("room_messages") as batch:
        batch.drop_constraint("fk_room_message_result_reply", type_="foreignkey")
        batch.drop_constraint("ck_room_message_reply_target", type_="check")
        batch.drop_column("reply_to_result_id")
    op.drop_table(_TABLE)
    if db.dialect.name == "postgresql":
        op.execute("DROP FUNCTION moldy_check_result_release()")
    for table in _ATTEMPTS:
        if db.dialect.name == "postgresql":
            op.execute(f"DROP TRIGGER ck_{table}_public_eligibility ON {table}")
        elif db.dialect.name == "sqlite":
            op.execute(f"DROP TRIGGER ck_{table}_public_eligibility")
        op.drop_column(table, _ELIGIBILITY)
    op.drop_index("uq_room_result_trace_scope", table_name="message_events")
