"""Capture committed assignment and wait transitions before journal publication."""

import sqlalchemy as sa

from alembic import op
from app.config import settings
from app.migrations import room_status_source, room_wait_event_source
from app.migrations.org_authz_v1.rls_activation import app_role
from app.migrations.org_authz_v1.rls_policies import create_policy_sql, enable_sql, table_policy

revision = "i77_room_status_outbox"
down_revision = "i76_room_results"
branch_labels = None
depends_on = None

_TABLE = room_status_source.TABLE


def upgrade() -> None:
    op.create_table(
        _TABLE,
        sa.Column("seq", sa.BigInteger().with_variant(sa.Integer(), "sqlite"), primary_key=True),
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        sa.Column("org_id", sa.Uuid(), nullable=False),
        sa.Column("room_id", sa.Uuid(), nullable=False),
        sa.Column("request_id", sa.Uuid(), nullable=False),
        sa.Column("assignment_id", sa.Uuid(), nullable=False),
        sa.Column("origin_kind", sa.String(16), nullable=False),
        sa.Column("origin_id", sa.Uuid(), nullable=False),
        sa.Column("object_version", sa.Integer()),
        sa.Column("recipient_user_id", sa.Uuid()),
        sa.Column("attempt_no", sa.Integer(), nullable=False),
        sa.Column("is_current", sa.Boolean(), nullable=False),
        sa.Column("status", sa.String(24), nullable=False),
        sa.Column("wait_reason", sa.String(40)),
        sa.Column("coarse_changed", sa.Boolean(), nullable=False),
        sa.CheckConstraint("attempt_no > 0", name="ck_room_status_source_attempt"),
        sa.CheckConstraint(
            "(origin_kind='assignment' AND origin_id=assignment_id AND recipient_user_id IS NULL)"
            " OR (origin_kind IN ('approval','wait') AND recipient_user_id IS NOT NULL)",
            name="ck_room_status_source_kind",
        ),
        sqlite_autoincrement=True,
    )
    op.create_index("ix_room_status_source_room", _TABLE, ["room_id", "seq"])
    db = op.get_bind()
    is_pg = db.dialect.name == "postgresql"
    if is_pg:
        quote = db.dialect.identifier_preparer.quote
        for sql in create_policy_sql(quote, table_policy(quote, _TABLE)):
            op.execute(sa.text(sql))
        role = app_role(db)
        if role:
            op.execute(sa.text(f"GRANT SELECT, INSERT, DELETE ON {_TABLE} TO {quote(role)}"))
            op.execute(sa.text(f"GRANT USAGE ON SEQUENCE {_TABLE}_seq_seq TO {quote(role)}"))
        if settings.db_rls_enabled:
            for sql in enable_sql(quote, (_TABLE,)):
                op.execute(sa.text(sql))
    for module in (room_status_source, room_wait_event_source):
        for sql in module.postgres_trigger_sql() if is_pg else module.sqlite_trigger_sql():
            op.execute(sa.text(sql))


def downgrade() -> None:
    db = op.get_bind()
    is_pg = db.dialect.name == "postgresql"
    if is_pg:
        op.execute("SET LOCAL row_security = off")
        # Stop new source writes while checking that every committed transition was drained.
        op.execute(
            "LOCK TABLE room_assignments, room_question_waits, approval_requests "
            "IN SHARE ROW EXCLUSIVE MODE"
        )
        op.execute(sa.text(f"LOCK TABLE {_TABLE} IN ACCESS EXCLUSIVE MODE"))
    if db.scalar(sa.select(sa.literal(1)).select_from(sa.table(_TABLE)).limit(1)):
        raise RuntimeError("Project outstanding Room status transitions before downgrading")
    for module in (room_wait_event_source, room_status_source):
        for sql in (
            module.drop_postgres_trigger_sql() if is_pg else module.drop_sqlite_trigger_sql()
        ):
            op.execute(sa.text(sql))
    op.drop_table(_TABLE)
