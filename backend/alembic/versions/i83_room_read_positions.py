"""Store read positions for members and followed threads."""

import sqlalchemy as sa

from alembic import op
from app.config import settings
from app.migrations.org_authz_v1.rls_activation import app_role
from app.migrations.org_authz_v1.rls_policies import TablePolicy, create_policy_sql, enable_sql

revision = "i83_room_read_positions"
down_revision = "i82_room_join_position"
branch_labels = None
depends_on = None
_TABLE = "room_read_positions"


def upgrade() -> None:
    op.create_index(
        "uq_room_period_read_scope",
        "room_member_periods",
        ["id", "room_id", "org_id", "tenant_id"],
        unique=True,
    )
    op.create_table(
        _TABLE,
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        sa.Column("org_id", sa.Uuid(), nullable=False),
        sa.Column("room_id", sa.Uuid(), nullable=False),
        sa.Column("period_id", sa.Uuid(), nullable=False),
        sa.Column("thread_id", sa.Uuid()),
        sa.Column("visibility_digest", sa.String(64), nullable=False),
        sa.Column("last_read_seq", sa.BigInteger(), nullable=False),
        sa.Column("pending", sa.JSON(), nullable=False),
        sa.Column("pending_until", sa.DateTime(timezone=True)),
        sa.ForeignKeyConstraint(
            ["period_id", "room_id", "org_id", "tenant_id"],
            [
                "room_member_periods.id",
                "room_member_periods.room_id",
                "room_member_periods.org_id",
                "room_member_periods.tenant_id",
            ],
            ondelete="CASCADE",
            name="fk_room_read_period",
        ),
        sa.ForeignKeyConstraint(
            ["thread_id", "room_id"],
            ["room_messages.id", "room_messages.room_id"],
            ondelete="CASCADE",
            name="fk_room_read_thread",
        ),
        sa.CheckConstraint("last_read_seq >= 0", name="ck_room_read_position"),
    )
    op.create_index(
        "uq_room_read_period",
        _TABLE,
        ["period_id"],
        unique=True,
        postgresql_where=sa.text("thread_id IS NULL"),
        sqlite_where=sa.text("thread_id IS NULL"),
    )
    op.create_index("uq_room_read_thread", _TABLE, ["period_id", "thread_id"], unique=True)
    db = op.get_bind()
    if db.dialect.name != "postgresql":
        return
    quote = db.dialect.identifier_preparer.quote_identifier
    match = (
        "(current_setting('app.scope', true) = 'platform') OR "
        "tenant_id = nullif(current_setting('app.tenant_id', true), '')::uuid"
    )
    for statement in create_policy_sql(quote, TablePolicy(_TABLE, match, match)):
        db.exec_driver_sql(statement)
    if settings.db_rls_enabled:
        for statement in enable_sql(quote, (_TABLE,)):
            db.exec_driver_sql(statement)
    role = app_role(db)
    grantees = f"PUBLIC, {quote(role)}" if role else "PUBLIC"
    db.exec_driver_sql(f"REVOKE ALL PRIVILEGES ON TABLE {_TABLE} FROM {grantees}")
    if role:
        db.exec_driver_sql(
            f"GRANT SELECT, INSERT, UPDATE, DELETE ON TABLE {_TABLE} TO {quote(role)}"
        )
        if db.scalar(
            sa.text("SELECT has_table_privilege(:role, :name, 'TRUNCATE')"),
            {"role": role, "name": _TABLE},
        ):
            raise RuntimeError("Room read position role inherits TRUNCATE")


def downgrade() -> None:
    db = op.get_bind()
    if db.dialect.name == "postgresql":
        op.execute("SET LOCAL row_security = off")
        op.execute("LOCK TABLE room_read_positions IN ACCESS EXCLUSIVE MODE")
    if db.scalar(sa.text("SELECT EXISTS (SELECT 1 FROM room_read_positions)")):
        raise RuntimeError("Retain member read positions before downgrading i83")
    op.drop_table(_TABLE)
    op.drop_index("uq_room_period_read_scope", table_name="room_member_periods")
