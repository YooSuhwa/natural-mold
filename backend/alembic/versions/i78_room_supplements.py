"""Bind each protected requester supplement to its original scope and receiving attempt."""

from collections.abc import Iterator
from contextlib import contextmanager

import sqlalchemy as sa

from alembic import op
from app.config import settings
from app.migrations import room_supplement_integrity as guards
from app.migrations.org_authz_v1.rls_activation import app_role
from app.migrations.org_authz_v1.rls_policies import create_policy_sql, enable_sql, table_policy

revision = "i78_room_supplements"
down_revision = "i77_room_status_outbox"
branch_labels = None
depends_on = None

_TABLE = "room_supplements"
_CHECK = "ck_room_work_command_operation"
_OPERATIONS = (
    "'cancel','retry','reassign','confirm_proposal','reject_proposal',"
    "'confirm_retry','confirm_failure'"
)


@contextmanager
def _existing_triggers() -> Iterator[None]:
    # SQLite copies tables for ALTER. Remove cross-table triggers while names temporarily
    # disappear, then restore the original DDL, including the i77 status outbox triggers.
    db = op.get_bind()
    original: list[tuple[str, str]] = []
    if db.dialect.name == "sqlite":
        original = list(
            db.exec_driver_sql("SELECT name,sql FROM sqlite_master WHERE type='trigger'").tuples()
        )
        for name, _ in original:
            db.exec_driver_sql(f"DROP TRIGGER {db.dialect.identifier_preparer.quote(name)}")
    yield
    for _, sql in original:
        db.exec_driver_sql(sql)


def upgrade() -> None:
    op.create_table(
        "room_supplements",
        sa.Column("request_id", sa.Uuid(), nullable=False),
        sa.Column("task_id", sa.Uuid(), nullable=False),
        sa.Column("assignment_id", sa.Uuid(), nullable=False),
        sa.Column("requester_user_id", sa.Uuid(), nullable=False),
        sa.Column("member_period_id", sa.Uuid(), nullable=False),
        sa.Column("receipt_id", sa.Uuid(), nullable=False),
        sa.Column("placement", sa.String(length=16), nullable=False),
        sa.Column("sequence_no", sa.Integer(), nullable=False),
        sa.Column("body", sa.Text(), nullable=False),
        sa.Column("body_digest", sa.String(length=64), nullable=False),
        sa.Column("policy_version", sa.String(length=64), nullable=False),
        sa.Column("policy_semantic_digest", sa.String(length=64), nullable=False),
        sa.Column("detector_version", sa.String(length=128), nullable=False),
        sa.Column("source_run_id", sa.Uuid(), nullable=True),
        sa.Column("source_input_id", sa.Uuid(), nullable=True),
        sa.Column("branch_checkpoint_id", sa.String(length=64), nullable=True),
        sa.Column("interrupt_set_digest", sa.String(length=64), nullable=True),
        sa.Column("delivery_run_id", sa.Uuid(), nullable=True),
        sa.Column("dispatched_run_id", sa.Uuid(), nullable=True),
        sa.Column("dispatched_model_call_id", sa.Uuid(), nullable=True),
        sa.Column("dispatched_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("confirmed_reply_digest", sa.String(64)),
        sa.CheckConstraint(
            "confirmed_reply_digest IS NULL OR (dispatched_at IS NOT NULL AND "
            "length(confirmed_reply_digest) = 64)",
            name="ck_room_supplement_confirmed_reply",
        ),
        sa.Column("review_required_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("room_id", sa.Uuid(), nullable=False),
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("org_id", sa.Uuid(), nullable=False),
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        sa.CheckConstraint(
            "(dispatched_at IS NULL AND dispatched_run_id IS NULL AND "
            "dispatched_model_call_id IS NULL) OR (dispatched_at IS NOT NULL AND "
            "dispatched_run_id IS NOT NULL AND dispatched_model_call_id IS NOT NULL AND "
            "review_required_at IS NULL AND ((placement='running' AND dispatched_run_id = "
            "source_run_id) OR (placement='held' AND delivery_run_id IS NOT NULL AND "
            "dispatched_run_id = delivery_run_id)))",
            name="ck_room_supplement_dispatch",
        ),
        sa.CheckConstraint(
            "(placement = 'held' AND interrupt_set_digest IS NOT NULL AND "
            "length(interrupt_set_digest) = 64) OR (placement != 'held' AND "
            "interrupt_set_digest IS NULL AND branch_checkpoint_id IS NULL AND "
            "delivery_run_id IS NULL)",
            name="ck_room_supplement_held",
        ),
        sa.CheckConstraint(
            "(placement IN ('next_attempt','queued') AND source_run_id IS NULL AND "
            "source_input_id IS NULL) OR (placement IN ('running','held') AND source_run_id "
            "IS NOT NULL AND source_input_id IS NOT NULL)",
            name="ck_room_supplement_placement",
        ),
        sa.CheckConstraint(
            "review_required_at IS NULL OR placement IN ('running','held')",
            name="ck_room_supplement_review",
        ),
        sa.CheckConstraint(
            "length(body) > 0 AND length(body_digest) = 64 AND length(policy_version) = 64 "
            "AND length(policy_semantic_digest) = 64 AND length(detector_version) > 0",
            name="ck_room_supplement_proof",
        ),
        sa.CheckConstraint("sequence_no > 0", name="ck_room_supplement_sequence"),
        sa.ForeignKeyConstraint(
            ["assignment_id", "room_id", "request_id", "task_id"],
            [
                "room_assignments.id",
                "room_assignments.room_id",
                "room_assignments.request_id",
                "room_assignments.task_id",
            ],
            name="fk_room_supplement_attempt",
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["request_id", "requester_user_id"],
            ["room_requests.id", "room_requests.requester_user_id"],
            name="fk_room_supplement_requester",
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["room_id", "org_id", "tenant_id"],
            ["rooms.id", "rooms.org_id", "rooms.tenant_id"],
            name="fk_room_supplements_room_scope",
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["room_id", "receipt_id"],
            ["room_command_receipts.room_id", "room_command_receipts.id"],
            name="fk_room_supplement_receipt",
            initially="DEFERRED",
            deferrable=True,
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("assignment_id", "sequence_no", name="uq_room_supplement_sequence"),
        sa.UniqueConstraint(
            "id", "room_id", "request_id", "task_id", name="uq_room_supplement_task"
        ),
        sa.UniqueConstraint("receipt_id", name="uq_room_supplement_receipt"),
    )
    op.create_index(
        "ix_room_supplement_review",
        _TABLE,
        ["room_id", "review_required_at", "id"],
        sqlite_where=sa.text("review_required_at IS NOT NULL"),
        postgresql_where=sa.text("review_required_at IS NOT NULL"),
    )
    with _existing_triggers():
        with op.batch_alter_table("room_work_commands") as batch:
            batch.drop_constraint(_CHECK, type_="check")
            batch.create_check_constraint(_CHECK, f"operation IN ({_OPERATIONS},'followup')")
        with op.batch_alter_table("room_assignments") as batch:
            batch.add_column(sa.Column("supplement_id", sa.Uuid()))
            batch.add_column(
                sa.Column(
                    "requester_supplement_consumed",
                    sa.Boolean(),
                    nullable=False,
                    server_default=sa.false(),
                )
            )
            batch.create_foreign_key(
                "fk_room_assignment_supplement",
                _TABLE,
                ["supplement_id", "room_id", "request_id", "task_id"],
                ["id", "room_id", "request_id", "task_id"],
                deferrable=True,
                initially="DEFERRED",
            )
    db = op.get_bind()
    postgres = db.dialect.name == "postgresql"
    if postgres:
        quote = db.dialect.identifier_preparer.quote
        for sql in create_policy_sql(quote, table_policy(quote, _TABLE)):
            op.execute(sa.text(sql))
        if role := app_role(db):
            op.execute(
                sa.text(f"GRANT SELECT, INSERT, UPDATE, DELETE ON {_TABLE} TO {quote(role)}")
            )
        if settings.db_rls_enabled:
            for sql in enable_sql(quote, (_TABLE,)):
                op.execute(sa.text(sql))
        schema = db.execute(sa.text("SELECT current_schema()")).scalar_one()
        trigger_sql = guards.postgres_triggers(
            db.dialect.identifier_preparer.quote_identifier(schema)
        )
    else:
        trigger_sql = guards.sqlite_triggers()
    for sql in trigger_sql:
        op.execute(sa.text(sql))


def downgrade() -> None:
    db = op.get_bind()
    postgres = db.dialect.name == "postgresql"
    if postgres:
        op.execute("SET LOCAL row_security = off")
        op.execute(
            "LOCK TABLE room_assignments, room_command_receipts, room_supplements, "
            "room_work_commands IN ACCESS EXCLUSIVE MODE"
        )
    if db.scalar(
        sa.text(
            "SELECT EXISTS (SELECT 1 FROM room_supplements) OR EXISTS (SELECT 1 FROM "
            "room_work_commands WHERE operation='followup') OR EXISTS (SELECT 1 FROM "
            "room_assignments WHERE requester_supplement_consumed OR supplement_id IS NOT "
            "NULL) OR EXISTS (SELECT 1 FROM room_command_receipts WHERE "
            "operation='room_followup')"
        )
    ):
        raise RuntimeError("Retain accepted Room followups before downgrading i78_room_supplements")
    for sql in guards.drop_triggers(postgres=postgres):
        op.execute(sa.text(sql))
    with _existing_triggers():
        with op.batch_alter_table("room_assignments") as batch:
            batch.drop_constraint("fk_room_assignment_supplement", type_="foreignkey")
            batch.drop_column("requester_supplement_consumed")
            batch.drop_column("supplement_id")
        with op.batch_alter_table("room_work_commands") as batch:
            batch.drop_constraint(_CHECK, type_="check")
            batch.create_check_constraint(_CHECK, f"operation IN ({_OPERATIONS})")
    op.drop_table(_TABLE)
