"""SQLite's i78 table rebuild must preserve populated rows and cross-table status triggers."""

import pytest
import sqlalchemy as sa
from sqlalchemy.exc import IntegrityError

from app.migrations.sqlite_batch import apply_sqlite_migrations
from tests.authz.scope_migration_fixture import execute


def test_i78_preserves_sqlite_foreign_keys_and_existing_triggers() -> None:
    engine = sa.create_engine("sqlite://")
    revision = "i78_room_supplements"
    with engine.connect() as db:
        db.exec_driver_sql("PRAGMA foreign_keys=ON")
        for sql in (
            "CREATE TABLE rooms(id TEXT, org_id TEXT, tenant_id TEXT, UNIQUE(id,org_id,tenant_id))",
            "CREATE TABLE room_requests(id TEXT, requester_user_id TEXT, room_id TEXT, "
            "member_period_id TEXT, UNIQUE(id,requester_user_id))",
            "CREATE TABLE room_member_periods(id TEXT, room_id TEXT, user_id TEXT)",
            "CREATE TABLE room_command_receipts(id TEXT, room_id TEXT, actor_user_id TEXT, "
            "org_id TEXT, tenant_id TEXT, operation TEXT, member_period_id TEXT, "
            "UNIQUE(room_id,id))",
            "CREATE TABLE room_assignments(id TEXT PRIMARY KEY, room_id TEXT, request_id TEXT, "
            "task_id TEXT, UNIQUE(id,room_id,request_id,task_id))",
            "CREATE TABLE room_assignment_runs(assignment_id TEXT, run_id TEXT, input_id TEXT, "
            "parent_run_id TEXT)",
            "CREATE TABLE room_work_commands(id TEXT, operation TEXT, "
            "CONSTRAINT ck_room_work_command_operation CHECK(operation = 'retry'))",
            "CREATE TABLE status_observers(attempt TEXT REFERENCES room_assignments(id))",
            "CREATE TRIGGER existing_assignment_transition AFTER UPDATE ON room_assignments "
            "BEGIN INSERT INTO status_observers VALUES(NEW.id); END",
            "CREATE TRIGGER existing_reader BEFORE INSERT ON status_observers "
            "WHEN NOT EXISTS(SELECT 1 FROM room_assignments WHERE id=NEW.attempt) "
            "BEGIN SELECT RAISE(ABORT,'missing assignment'); END",
            "INSERT INTO room_assignments VALUES('attempt','room','request','task')",
            "INSERT INTO room_work_commands VALUES('kept','retry')",
            "INSERT INTO status_observers VALUES('attempt')",
        ):
            db.exec_driver_sql(sql)
        db.commit()
        for downgrade in (False, True, False):

            def migrate(*, down: bool = downgrade) -> None:
                execute(db, revision, downgrade=down)

            apply_sqlite_migrations(db, migrate)
            assert not db.exec_driver_sql("PRAGMA foreign_key_check").all()
            assert db.exec_driver_sql("SELECT id FROM room_work_commands").scalar_one() == "kept"
            count = db.exec_driver_sql("SELECT COUNT(*) FROM status_observers").scalar_one()
            db.exec_driver_sql("UPDATE room_assignments SET id=id")
            assert (
                db.exec_driver_sql("SELECT COUNT(*) FROM status_observers").scalar_one()
                == count + 1
            )
            db.commit()
            with pytest.raises(IntegrityError, match="missing assignment"):
                db.exec_driver_sql("INSERT INTO status_observers VALUES('unknown')")
            db.rollback()
    engine.dispose()
