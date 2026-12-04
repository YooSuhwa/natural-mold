"""Exercise the Alembic SQLite entry point with a populated pre-journal Room."""

from collections.abc import Iterator
from pathlib import Path
from uuid import uuid4

import pytest
import sqlalchemy as sa
from alembic.config import Config
from alembic.migration import MigrationContext
from alembic.operations import Operations
from alembic.script import ScriptDirectory
from sqlalchemy import event
from sqlalchemy.engine import Connection, Engine
from sqlalchemy.engine.interfaces import DBAPIConnection
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext import asyncio as sqlalchemy_asyncio
from sqlalchemy.pool import ConnectionPoolEntry, NullPool

from alembic import command

BEFORE = "i72_room_work"
TARGET = "i73_room_journal"
JOURNAL = {"room_command_receipts", "room_message_versions", "room_events"}
type Migration = tuple[Config, Engine, dict[str, sa.Table], list[int], int]


def _seed(cfg: Config, db: Connection) -> dict[str, sa.Table]:
    # Only the historical parent keys used by these five i72 tables are needed.
    db.exec_driver_sql(
        "CREATE TABLE rooms(id CHAR(32) PRIMARY KEY, org_id CHAR(32), tenant_id CHAR(32), "
        "UNIQUE(id, org_id, tenant_id))"
    )
    db.exec_driver_sql(
        "CREATE TABLE conversations(id CHAR(32) PRIMARY KEY, org_id CHAR(32), "
        "tenant_id CHAR(32), user_id CHAR(32), source TEXT, "
        "UNIQUE(id, org_id, tenant_id, user_id, source))"
    )
    revision = ScriptDirectory.from_config(cfg).get_revision(BEFORE)
    assert revision is not None
    i72 = revision.module
    with Operations.context(MigrationContext.configure(db)):
        i72._create_room_messages()
        i72._create_room_requests()
        i72._create_room_tasks()
        i72._create_room_execution_bindings()
        i72._create_room_assignments()
    names = ("rooms", "room_messages", "room_requests", "room_tasks", "room_assignments")
    tables = {
        name: sa.Table(name, sa.MetaData(), autoload_with=db, resolve_fks=False) for name in names
    }
    ids = {name: uuid4().hex for name in names}
    org = {"org_id": uuid4().hex, "tenant_id": uuid4().hex}
    actor = uuid4().hex
    db.execute(tables["rooms"].insert().values(id=ids["rooms"], **org))

    def add(name: str, **fields: object) -> None:
        db.execute(
            tables[name].insert().values(id=ids[name], room_id=ids["rooms"], **org, **fields)
        )

    add(
        "room_messages",
        thread_id=ids["room_messages"],
        author_user_id=actor,
        client_request_id="first",
        body="Historical post",
    )
    add(
        "room_requests",
        message_id=ids["room_messages"],
        requester_user_id=actor,
        member_period_id=uuid4().hex,
    )
    add("room_tasks", request_id=ids["room_requests"])
    add(
        "room_assignments",
        request_id=ids["room_requests"],
        task_id=ids["room_tasks"],
        room_agent_id=uuid4().hex,
        agent_id=uuid4().hex,
        identity_mode="fixed",
        credential_subject_user_id=actor,
        attempt_no=1,
    )
    db.exec_driver_sql("CREATE TABLE alembic_version(version_num VARCHAR(32) PRIMARY KEY)")
    db.exec_driver_sql("INSERT INTO alembic_version VALUES (?)", (BEFORE,))
    assert not db.exec_driver_sql("PRAGMA foreign_key_check").all()
    return tables


@pytest.fixture(params=(0, 1), ids=("foreign-keys-off", "foreign-keys-on"))
def migration(
    request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> Iterator[Migration]:
    path = tmp_path / "journal.sqlite"
    cfg = Config()
    cfg.set_main_option("script_location", str(Path(__file__).resolve().parents[2] / "alembic"))
    url = f"sqlite+aiosqlite:///{path}"
    cfg.attributes["database_url"] = url
    engine = sa.create_engine(f"sqlite:///{path}")
    with engine.begin() as db:
        db.exec_driver_sql("PRAGMA foreign_keys = ON")
        tables = _seed(cfg, db)
    migration_engine = sqlalchemy_asyncio.create_async_engine(url, poolclass=NullPool)
    mode: int = request.param
    closed: list[int] = []

    @event.listens_for(migration_engine.sync_engine, "connect")
    def configure(connection: DBAPIConnection, _record: ConnectionPoolEntry) -> None:
        cursor = connection.cursor()
        cursor.execute("PRAGMA foreign_keys = ON" if mode else "PRAGMA foreign_keys = OFF")
        cursor.close()

    @event.listens_for(migration_engine.sync_engine, "close")
    def observe(connection: DBAPIConnection, _record: ConnectionPoolEntry) -> None:
        cursor = connection.cursor()
        cursor.execute("PRAGMA foreign_keys")
        setting = cursor.fetchone()
        assert setting is not None
        closed.append(setting[0])
        cursor.close()

    # Use the same engine for Alembic so its physical connection can be observed at close.
    monkeypatch.setattr(
        sqlalchemy_asyncio, "async_engine_from_config", lambda *_args, **_kwargs: migration_engine
    )
    try:
        yield cfg, engine, tables, closed, mode
    finally:
        engine.dispose()


def _rows(db: Connection, tables: dict[str, sa.Table]) -> dict[str, list[sa.Row]]:
    return {
        name: list(db.execute(sa.select(table).order_by(table.c.id)))
        for name, table in tables.items()
    }


def test_existing_work_survives_journal_upgrade_and_downgrade(migration: Migration) -> None:
    cfg, engine, tables, closed, mode = migration
    with engine.connect() as db:
        before = _rows(db, tables)
    command.upgrade(cfg, TARGET)
    with engine.begin() as db:
        assert _rows(db, tables) == before
        assert db.exec_driver_sql("SELECT version_num FROM alembic_version").scalar_one() == TARGET
        assert db.exec_driver_sql("SELECT version, body FROM room_message_versions").one() == (
            1,
            "Historical post",
        )
        assert db.exec_driver_sql("SELECT count(*) FROM room_events").scalar_one() == 0
        assert db.exec_driver_sql("SELECT input_version FROM room_assignments").scalar_one() == 1
        with pytest.raises(IntegrityError, match="immutable"):
            db.exec_driver_sql(
                "UPDATE room_assignments SET input_version=NULL, input_message_id=NULL"
            )
        assert not db.exec_driver_sql("PRAGMA foreign_key_check").all()
    command.downgrade(cfg, BEFORE)
    with engine.connect() as db:
        assert db.exec_driver_sql("SELECT version_num FROM alembic_version").scalar_one() == BEFORE
        assert not JOURNAL.intersection(sa.inspect(db).get_table_names())
        assert not db.exec_driver_sql("PRAGMA foreign_key_check").all()
        assert _rows(db, tables) == before
    assert closed == [mode, mode]


def test_invalid_existing_link_rolls_back_ddl_and_restores_foreign_keys(
    migration: Migration,
) -> None:
    cfg, engine, tables, closed, mode = migration
    with engine.begin() as db:
        db.exec_driver_sql("PRAGMA foreign_keys = OFF")
        db.exec_driver_sql("UPDATE room_tasks SET request_id=?", (uuid4().hex,))
        assert db.exec_driver_sql("PRAGMA foreign_key_check").first() is not None
        before = _rows(db, tables)
        catalog = db.exec_driver_sql("SELECT name, sql FROM sqlite_master ORDER BY name").all()

    with pytest.raises(RuntimeError, match="invalid foreign key"):
        command.upgrade(cfg, TARGET)

    with engine.connect() as db:
        assert db.exec_driver_sql("SELECT version_num FROM alembic_version").scalar_one() == BEFORE
        assert (
            db.exec_driver_sql("SELECT name, sql FROM sqlite_master ORDER BY name").all() == catalog
        )
        assert _rows(db, tables) == before
    assert closed == [mode]
