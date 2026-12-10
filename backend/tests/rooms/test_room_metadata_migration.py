"""SQLite must retain journal guards and references when i75 rebuilds their tables."""

import pytest
import sqlalchemy as sa
from sqlalchemy.exc import IntegrityError

from app.migrations.sqlite_batch import apply_sqlite_migrations
from tests.authz.scope_migration_fixture import execute


def test_metadata_migration_preserves_populated_references_and_prior_triggers() -> None:
    engine = sa.create_engine("sqlite://")
    with engine.connect() as db:
        db.exec_driver_sql("PRAGMA foreign_keys=ON")
        for stmt in (
            "CREATE TABLE rooms (id TEXT PRIMARY KEY)",
            "CREATE TABLE room_command_receipts (room_id TEXT, id TEXT, UNIQUE(room_id,id))",
            "CREATE TABLE room_instruction_versions (id TEXT PRIMARY KEY, "
            "room_id TEXT REFERENCES rooms ON DELETE CASCADE, tenant_id TEXT, org_id TEXT, "
            "created_by TEXT, version INTEGER, body TEXT, created_at TEXT)",
            "CREATE TABLE room_assignments (id TEXT PRIMARY KEY, "
            "room_id TEXT REFERENCES rooms ON DELETE CASCADE, input_version INTEGER)",
            "CREATE TRIGGER ck_room_assignments_journal_immutable "
            "BEFORE UPDATE ON room_assignments WHEN OLD.input_version "
            "IS DISTINCT FROM NEW.input_version "
            "BEGIN SELECT RAISE(ABORT,'input is immutable'); END",
            "INSERT INTO rooms VALUES ('room')",
            "INSERT INTO room_assignments VALUES ('attempt','room',1)",
            "INSERT INTO room_instruction_versions(id,room_id,version,body) "
            "VALUES ('legacy','room',1,'original')",
        ):
            db.exec_driver_sql(stmt)
        db.commit()
        for down in (False, True, False):
            apply_sqlite_migrations(
                db, lambda down=down: execute(db, "i75_room_metadata", downgrade=down)
            )
            assert db.exec_driver_sql("PRAGMA foreign_key_check").all() == []
            assert db.exec_driver_sql("SELECT id FROM room_assignments").scalar_one() == "attempt"
            with pytest.raises(IntegrityError, match="input is immutable"):
                db.exec_driver_sql("UPDATE room_assignments SET input_version=2")
            if not down:
                for stmt in (
                    "UPDATE room_assignments SET instruction_version_id='legacy'",
                    "UPDATE room_instruction_versions SET body='rewritten'",
                ):
                    with pytest.raises(IntegrityError, match="instructions are immutable"):
                        db.exec_driver_sql(stmt)
            db.commit()

        db.exec_driver_sql("UPDATE rooms SET metadata_version=1")
        db.commit()
        with pytest.raises(RuntimeError, match="Archive protected room metadata"):
            apply_sqlite_migrations(db, lambda: execute(db, "i75_room_metadata", downgrade=True))
        assert db.exec_driver_sql("SELECT metadata_version FROM rooms").scalar_one() == 1
    engine.dispose()
