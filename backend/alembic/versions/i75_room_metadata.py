"""Version room settings and pin a verified room instruction to its assignment."""

from collections.abc import Iterator
from contextlib import contextmanager

import sqlalchemy as sa
from alembic.operations import BatchOperations

from alembic import op

revision = "i75_room_metadata"
down_revision = "i74_room_files"
branch_labels = None
depends_on = None


@contextmanager
def _alter(table: str) -> Iterator[BatchOperations]:
    # SQLite's move-and-copy ALTER does not copy triggers from earlier migrations.
    db = op.get_bind()
    original = {}
    lookup = sa.text("SELECT name, sql FROM sqlite_master WHERE type='trigger' AND tbl_name=:table")
    if db.dialect.name == "sqlite":
        original = dict(db.execute(lookup, {"table": table}).tuples().all())
    with op.batch_alter_table(table) as batch:
        yield batch
    if original:
        existing = set(db.scalars(lookup, {"table": table}))
        for name in original.keys() - existing:
            db.exec_driver_sql(original[name])


_PIN = "ck_room_assignment_instruction_immutable"
_PROOF = "ck_room_instruction_immutable"


def _guard(table: str, name: str, condition: str) -> None:
    statement = f"CREATE TRIGGER {name} BEFORE UPDATE ON {table} FOR EACH ROW WHEN ({condition}) "
    if op.get_bind().dialect.name == "postgresql":
        op.execute(statement + "EXECUTE FUNCTION moldy_immutable_room_execution()")
    elif op.get_bind().dialect.name == "sqlite":
        op.execute(statement + "BEGIN SELECT RAISE(ABORT, 'Room instructions are immutable'); END")


def upgrade() -> None:
    with _alter("rooms") as batch:
        batch.add_column(
            sa.Column("metadata_version", sa.Integer(), nullable=False, server_default="0")
        )
        batch.create_check_constraint("ck_rooms_metadata_version", "metadata_version >= 0")

    # Prior versions are retained without attesting a protection decision they never received.
    with _alter("room_instruction_versions") as batch:
        batch.add_column(sa.Column("receipt_id", sa.Uuid()))
        batch.add_column(sa.Column("body_digest", sa.String(64)))
        batch.add_column(sa.Column("policy_version", sa.String(64)))
        batch.add_column(sa.Column("policy_semantic_digest", sa.String(64)))
        batch.add_column(sa.Column("detector_version", sa.String(128)))
        batch.create_unique_constraint("uq_room_instruction_scope", ["room_id", "id"])
        batch.create_unique_constraint("uq_room_instruction_receipt", ["receipt_id"])
        batch.create_foreign_key(
            "fk_room_instruction_receipt",
            "room_command_receipts",
            ["room_id", "receipt_id"],
            ["room_id", "id"],
            deferrable=True,
            initially="DEFERRED",
        )
        batch.create_check_constraint(
            "ck_room_instruction_proof",
            "(receipt_id IS NULL AND body_digest IS NULL AND policy_version IS NULL "
            "AND policy_semantic_digest IS NULL AND detector_version IS NULL) OR "
            "(receipt_id IS NOT NULL AND body_digest IS NOT NULL AND policy_version IS NOT NULL "
            "AND policy_semantic_digest IS NOT NULL AND detector_version IS NOT NULL)",
        )

    with _alter("room_assignments") as batch:
        batch.add_column(sa.Column("instruction_version_id", sa.Uuid()))
        batch.create_foreign_key(
            "fk_room_assignment_instructions",
            "room_instruction_versions",
            ["room_id", "instruction_version_id"],
            ["room_id", "id"],
            deferrable=True,
            initially="DEFERRED",
        )
    _guard(
        "room_assignments",
        _PIN,
        "OLD.instruction_version_id IS DISTINCT FROM NEW.instruction_version_id",
    )
    immutable = (
        "id",
        "tenant_id",
        "org_id",
        "room_id",
        "version",
        "body",
        "created_at",
        "receipt_id",
        "body_digest",
        "detector_version",
        "policy_version",
        "policy_semantic_digest",
    )
    changed = " OR ".join(f"OLD.{field} IS DISTINCT FROM NEW.{field}" for field in immutable)
    # Account deletion may clear the optional live actor reference.
    _guard(
        "room_instruction_versions",
        _PROOF,
        changed
        + " OR (NEW.created_by IS NOT NULL AND OLD.created_by IS DISTINCT FROM NEW.created_by)",
    )


def downgrade() -> None:
    db = op.get_bind()
    postgres = db.dialect.name == "postgresql"
    if postgres:
        op.execute("SET LOCAL row_security = off")
        op.execute(
            "LOCK TABLE rooms, room_instruction_versions, room_assignments IN ACCESS EXCLUSIVE MODE"
        )
    if db.scalar(
        sa.text(
            "SELECT EXISTS (SELECT 1 FROM rooms WHERE metadata_version <> 0) OR "
            "EXISTS (SELECT 1 FROM room_instruction_versions WHERE receipt_id IS NOT NULL) OR "
            "EXISTS (SELECT 1 FROM room_assignments WHERE instruction_version_id IS NOT NULL)"
        )
    ):
        raise RuntimeError("Archive protected room metadata before downgrading i75_room_metadata")
    for table, name in (("room_assignments", _PIN), ("room_instruction_versions", _PROOF)):
        op.execute(f"DROP TRIGGER {name}" + (f" ON {table}" if postgres else ""))
    with _alter("room_assignments") as batch:
        batch.drop_constraint("fk_room_assignment_instructions", type_="foreignkey")
        batch.drop_column("instruction_version_id")

    with _alter("room_instruction_versions") as batch:
        batch.drop_constraint("ck_room_instruction_proof", type_="check")
        batch.drop_constraint("fk_room_instruction_receipt", type_="foreignkey")
        batch.drop_constraint("uq_room_instruction_receipt", type_="unique")
        batch.drop_constraint("uq_room_instruction_scope", type_="unique")
        for field in (
            "detector_version",
            "policy_semantic_digest",
            "policy_version",
            "body_digest",
            "receipt_id",
        ):
            batch.drop_column(field)

    with _alter("rooms") as batch:
        batch.drop_constraint("ck_rooms_metadata_version", type_="check")
        batch.drop_column("metadata_version")
