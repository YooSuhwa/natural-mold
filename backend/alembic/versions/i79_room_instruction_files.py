"""Pin immutable published file versions to an admitted room instruction version."""

import sqlalchemy as sa

from alembic import op
from app.config import settings
from app.migrations.org_authz_v1.rls_activation import app_role
from app.migrations.org_authz_v1.rls_policies import create_policy_sql, enable_sql, table_policy

revision = "i79_room_instruction_files"
down_revision = "i78_room_supplements"
branch_labels = None
depends_on = None

_TABLE = "room_instruction_files"


def upgrade() -> None:
    op.create_table(
        _TABLE,
        sa.Column("instruction_version_id", sa.Uuid(), nullable=False),
        sa.Column("file_version_id", sa.Uuid(), nullable=False),
        sa.Column("room_id", sa.Uuid(), nullable=False),
        sa.Column("org_id", sa.Uuid(), nullable=False),
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        sa.PrimaryKeyConstraint("instruction_version_id", "file_version_id"),
        sa.ForeignKeyConstraint(
            ["room_id", "org_id", "tenant_id"],
            ["rooms.id", "rooms.org_id", "rooms.tenant_id"],
            name="fk_room_instruction_files_room_scope",
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["room_id", "instruction_version_id"],
            ["room_instruction_versions.room_id", "room_instruction_versions.id"],
            name="fk_room_instruction_file_instructions",
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["room_id", "file_version_id"],
            ["room_file_versions.room_id", "room_file_versions.id"],
            name="fk_room_instruction_file_version",
            deferrable=True,
            initially="DEFERRED",
        ),
    )
    op.create_index("ix_room_instruction_files_tenant", _TABLE, ["tenant_id", "room_id"])
    op.create_index("ix_room_instruction_files_version", _TABLE, ["room_id", "file_version_id"])
    db = op.get_bind()
    trigger = (
        "CREATE TRIGGER ck_room_instruction_file_immutable BEFORE UPDATE "
        "ON room_instruction_files FOR EACH ROW "
    )
    if db.dialect.name == "postgresql":
        op.execute(trigger + "EXECUTE FUNCTION moldy_immutable_room_execution()")
        quote = db.dialect.identifier_preparer.quote
        for statement in create_policy_sql(quote, table_policy(quote, _TABLE)):
            op.execute(sa.text(statement))
        role = app_role(db)
        op.execute(sa.text(f"REVOKE ALL PRIVILEGES ON {_TABLE} FROM PUBLIC"))
        if role:
            # Installations may grant ALL via ALTER DEFAULT PRIVILEGES; TRUNCATE bypasses RLS.
            op.execute(sa.text(f"REVOKE ALL PRIVILEGES ON {_TABLE} FROM {quote(role)}"))
            op.execute(sa.text(f"GRANT SELECT, INSERT, DELETE ON {_TABLE} TO {quote(role)}"))
        if settings.db_rls_enabled:
            for statement in enable_sql(quote, (_TABLE,)):
                op.execute(sa.text(statement))
    elif db.dialect.name == "sqlite":
        op.execute(
            trigger + "BEGIN SELECT RAISE(ABORT, 'Room instruction files are immutable'); END"
        )


def downgrade() -> None:
    db = op.get_bind()
    if db.dialect.name == "postgresql":
        op.execute("SET LOCAL row_security = off")
        op.execute(sa.text(f"LOCK TABLE {_TABLE} IN ACCESS EXCLUSIVE MODE"))
    elif db.dialect.name == "sqlite":
        # Reserve the SQLite writer before checking emptiness and keep it through the DROP.
        db.exec_driver_sql("DELETE FROM room_instruction_files WHERE 1=0")
    if db.scalar(sa.select(sa.literal(1)).select_from(sa.table(_TABLE)).limit(1)):
        raise RuntimeError("Archive pinned Room instruction files before downgrading")
    op.drop_table(_TABLE)
