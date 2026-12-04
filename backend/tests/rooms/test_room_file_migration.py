"""Exercise the i74 Alembic entry point with pre-existing SQLite Room file versions."""

from pathlib import Path

import pytest
import sqlalchemy as sa
from alembic.config import Config
from sqlalchemy.engine import Connection
from sqlalchemy.exc import IntegrityError

from alembic import command

BEFORE = "i73_room_journal"
TARGET = "i74_room_files"
FILE_TABLES = {
    "room_file_objects",
    "room_file_candidates",
    "room_file_publications",
    "room_message_files",
    "room_message_file_outputs",
}


def _seed_pre_file_keys(db: Connection) -> None:
    # These are the i73 parent keys referenced by i74. Seed two distinct rooms.
    for ddl in (
        "organizations(id TEXT, tenant_id TEXT, UNIQUE(id,tenant_id))",
        "rooms(id TEXT PRIMARY KEY, org_id TEXT, tenant_id TEXT, UNIQUE(id,org_id,tenant_id))",
        "room_assignments(id TEXT, room_id TEXT, request_id TEXT, task_id TEXT, "
        "UNIQUE(id,room_id,request_id,task_id))",
        "room_assignment_runs(assignment_id TEXT, run_id TEXT, conversation_id TEXT, "
        "UNIQUE(assignment_id,run_id,conversation_id))",
        "room_file_versions(id TEXT PRIMARY KEY, room_id TEXT, name TEXT, storage_key TEXT)",
        "room_command_receipts(id TEXT, room_id TEXT, UNIQUE(room_id,id))",
        "room_message_versions(room_id TEXT, message_id TEXT, version INTEGER, "
        "UNIQUE(room_id,message_id,version))",
    ):
        db.exec_driver_sql("CREATE TABLE " + ddl)
    for suffix in ("a", "b"):
        org, tenant, room = f"org-{suffix}", f"tenant-{suffix}", f"room-{suffix}"
        db.exec_driver_sql("INSERT INTO organizations VALUES (?,?)", (org, tenant))
        db.exec_driver_sql("INSERT INTO rooms VALUES (?,?,?)", (room, org, tenant))
        db.exec_driver_sql(
            "INSERT INTO room_message_versions VALUES (?,?,1)", (room, f"message-{suffix}")
        )
        db.exec_driver_sql(
            "INSERT INTO room_file_versions VALUES (?,?,?,?)",
            (f"file-{suffix}", room, "legacy.txt", f"old/{suffix}"),
        )


def test_file_revision_round_trip_and_populated_rollback_guard(tmp_path: Path) -> None:
    path = tmp_path / "room-files.db"
    engine = sa.create_engine(f"sqlite:///{path}")
    cfg = Config("alembic.ini")
    cfg.attributes["database_url"] = f"sqlite+aiosqlite:///{path}"
    with engine.begin() as db:
        _seed_pre_file_keys(db)
    command.stamp(cfg, BEFORE)
    try:
        for revision in (TARGET, BEFORE, TARGET):
            if revision == TARGET:
                command.upgrade(cfg, TARGET)
            else:
                command.downgrade(cfg, BEFORE)
            with engine.connect() as db:
                assert (
                    db.exec_driver_sql("SELECT version_num FROM alembic_version").scalar_one()
                    == revision
                )
                schema = sa.inspect(db)
                live = FILE_TABLES.intersection(schema.get_table_names())
                assert live == (FILE_TABLES if revision == TARGET else set())
                assert db.exec_driver_sql(
                    "SELECT id, name, storage_key FROM room_file_versions ORDER BY id"
                ).all() == [("file-a", "legacy.txt", "old/a"), ("file-b", "legacy.txt", "old/b")]
                assert db.exec_driver_sql("PRAGMA foreign_key_check").all() == []
                for table in live:
                    assert db.scalar(sa.select(sa.func.count()).select_from(sa.table(table))) == 0

        insert = (
            "INSERT INTO room_message_files "
            "(id,room_id,org_id,tenant_id,message_id,message_version,file_version_id) "
            "VALUES (?,'room-a','org-a','tenant-a','message-a',1,?)"
        )
        with engine.begin() as db:
            db.exec_driver_sql("PRAGMA foreign_keys=ON")
            with pytest.raises(IntegrityError, match="FOREIGN KEY"), db.begin_nested():
                db.exec_driver_sql(insert, ("cross-room", "file-b"))
            db.exec_driver_sql(insert, ("local", "file-a"))
        with pytest.raises(RuntimeError, match="retention workflow"):
            command.downgrade(cfg, BEFORE)
        with engine.connect() as db:
            assert (
                db.exec_driver_sql("SELECT version_num FROM alembic_version").scalar_one() == TARGET
            )
            assert db.exec_driver_sql(
                "SELECT id,file_version_id FROM room_message_files"
            ).one() == ("local", "file-a")
    finally:
        engine.dispose()
