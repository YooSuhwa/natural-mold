"""Version ownership, immutable pins and rollback behavior on a populated SQLite database."""

from uuid import uuid4

import pytest
import sqlalchemy as sa
from sqlalchemy.exc import IntegrityError

from app.migrations.org_authz_v1.rls_manifest import DIRECT_TENANT
from app.services.platform.tenant_data_scope import company_tables
from tests.authz.scope_migration_fixture import execute

REVISION = "i79_room_instruction_files"
TABLE = "room_instruction_files"


def test_populated_instruction_file_pins_are_scope_closed_and_downgrade_safe() -> None:
    engine = sa.create_engine("sqlite://")
    with engine.connect() as db:
        db.exec_driver_sql("PRAGMA foreign_keys = ON")
        db.exec_driver_sql(
            "CREATE TABLE rooms (id TEXT PRIMARY KEY, org_id TEXT NOT NULL, "
            "tenant_id TEXT NOT NULL, UNIQUE(id,org_id,tenant_id))"
        )
        for table in ("room_instruction_versions", "room_file_versions"):
            db.exec_driver_sql(
                f"CREATE TABLE {table} (id TEXT PRIMARY KEY, room_id TEXT NOT NULL "
                "REFERENCES rooms ON DELETE CASCADE, UNIQUE(room_id,id))"
            )
        db.exec_driver_sql(
            "INSERT INTO rooms VALUES ('a','org-a','tenant-a'),('b','org-b','tenant-b')"
        )
        db.exec_driver_sql("INSERT INTO room_instruction_versions VALUES ('i-a','a'),('i-b','b')")
        db.exec_driver_sql("INSERT INTO room_file_versions VALUES ('f-a','a'),('f-b','b')")
        db.commit()
        execute(db, REVISION)
        db.commit()
        insert = (
            "INSERT INTO room_instruction_files "
            "(instruction_version_id,file_version_id,room_id,org_id,tenant_id) VALUES (?,?,?,?,?)"
        )
        rows = [("i-a", "f-a", "a", "org-a", "tenant-a"), ("i-b", "f-b", "b", "org-b", "tenant-b")]
        db.exec_driver_sql(insert, rows)
        db.commit()
        for invalid in (
            rows[0],
            ("i-b", "f-a", "a", "org-a", "tenant-a"),
            ("i-a", "f-b", "a", "org-a", "tenant-a"),
            ("i-a", "f-b", "a", "org-b", "tenant-b"),
        ):
            with pytest.raises(IntegrityError), db.begin():
                db.exec_driver_sql(insert, invalid)
            db.rollback()
        with pytest.raises(IntegrityError, match="immutable"):
            db.exec_driver_sql("UPDATE room_instruction_files SET file_version_id='f-b'")
        db.rollback()
        with pytest.raises(IntegrityError), db.begin():
            db.exec_driver_sql("DELETE FROM room_file_versions WHERE id='f-a'")
        db.rollback()
        with pytest.raises(RuntimeError, match="Archive pinned"):
            execute(db, REVISION, downgrade=True)
        db.rollback()
        assert db.exec_driver_sql("SELECT COUNT(*) FROM room_instruction_files").scalar_one() == 2
        db.exec_driver_sql("DELETE FROM rooms WHERE id='b'")
        db.exec_driver_sql("DELETE FROM room_instruction_versions WHERE id='i-a'")
        db.commit()
        assert db.exec_driver_sql("PRAGMA foreign_key_check").all() == []
        assert db.exec_driver_sql("SELECT id FROM room_file_versions").scalars().all() == ["f-a"]
        assert db.exec_driver_sql("SELECT COUNT(*) FROM room_instruction_files").scalar_one() == 0
        execute(db, REVISION, downgrade=True)
        assert not sa.inspect(db).has_table(TABLE)
        execute(db, REVISION)
        db.commit()
        assert db.exec_driver_sql("PRAGMA foreign_key_check").all() == []
    engine.dispose()


def test_instruction_file_pins_are_in_company_purge_order_and_rls() -> None:
    assert TABLE in DIRECT_TENANT
    order = [item.table.name for item in company_tables(uuid4())]
    for parent in ("rooms", "room_instruction_versions", "room_file_versions"):
        assert order.index(parent) < order.index(TABLE)
