"""Room result upgrades must preserve existing SQLite Room write guards and readers."""

import pytest
import sqlalchemy as sa
from sqlalchemy.exc import IntegrityError

from app.migrations.sqlite_batch import apply_sqlite_migrations
from tests.authz.scope_migration_fixture import execute


def test_i76_preserves_existing_message_readers_and_assignment_pins() -> None:
    engine = sa.create_engine("sqlite://")
    with engine.connect() as db:
        db.exec_driver_sql("PRAGMA foreign_keys=ON")
        for sql in (
            "CREATE TABLE rooms(id TEXT, org_id TEXT, tenant_id "
            "TEXT, UNIQUE(id, org_id, tenant_id))",
            "CREATE TABLE room_messages(id TEXT PRIMARY KEY, "
            "room_id TEXT, reply_to_message_id TEXT)",
            "CREATE TABLE room_assignments(id TEXT, room_id "
            "TEXT, request_id TEXT, input_version INTEGER, "
            "UNIQUE(id, room_id, request_id))",
            "CREATE TABLE room_assignment_runs(assignment_id "
            "TEXT, run_id TEXT, conversation_id TEXT, "
            "UNIQUE(assignment_id, run_id, conversation_id))",
            "CREATE TABLE message_events(id TEXT, conversation_id TEXT, assistant_msg_id TEXT)",
            "CREATE TABLE room_command_receipts(room_id TEXT, id TEXT, UNIQUE(room_id, id))",
            "CREATE TABLE mentions(message_id TEXT REFERENCES room_messages(id))",
            "CREATE TRIGGER check_reader BEFORE INSERT ON mentions WHEN NOT EXISTS "
            "(SELECT 1 FROM room_messages WHERE id=NEW.message_id) "
            "BEGIN SELECT RAISE(ABORT,'unknown reply'); END",
            "CREATE TRIGGER check_original_message BEFORE UPDATE OF id ON room_messages "
            "BEGIN SELECT RAISE(ABORT,'stable message identity'); END",
            "CREATE TRIGGER check_assignment_input BEFORE UPDATE "
            "OF input_version ON room_assignments "
            "BEGIN SELECT RAISE(ABORT,'stable admission'); END",
            "INSERT INTO room_messages VALUES('m', 'room', NULL)",
            "INSERT INTO room_assignments VALUES('a','room','request',1)",
            "INSERT INTO mentions VALUES('m')",
        ):
            db.exec_driver_sql(sql)
        db.commit()
        for down in (False, True, False):

            def migrate(*, rollback: bool = down) -> None:
                execute(db, "i76_room_results", downgrade=rollback)

            apply_sqlite_migrations(db, migrate)
            assert db.exec_driver_sql("SELECT message_id FROM mentions").scalar_one() == "m"
            assert db.exec_driver_sql("PRAGMA foreign_key_check").all() == []
            with pytest.raises(IntegrityError, match="stable message identity"):
                db.exec_driver_sql("UPDATE room_messages SET id='edited'")
            with pytest.raises(IntegrityError, match="unknown reply"):
                db.exec_driver_sql("INSERT INTO mentions VALUES('other')")
            with pytest.raises(IntegrityError, match="stable admission"):
                db.exec_driver_sql("UPDATE room_assignments SET input_version=2")
            db.rollback()
    engine.dispose()
