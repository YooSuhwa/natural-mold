"""The unit suite's SQLite database: a new file for every test, a connection for every session.

While all sessions shared one connection, a rollback, an error or a cancellation in one of them
reached the others. Now each has its own transaction, as on PostgreSQL. SQLite still takes one
writer at a time: a second one waits five seconds and then fails with a warning in its test.
"""

from __future__ import annotations

import atexit
import shutil
import sqlite3
import tempfile
import warnings
from pathlib import Path
from typing import Any

import pytest
from sqlalchemy import create_engine, event
from sqlalchemy.engine import ExceptionContext
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

_root = Path(tempfile.mkdtemp(prefix="moldy-unit-"))
atexit.register(shutil.rmtree, _root, ignore_errors=True)
_empty = _root / "empty.sqlite"
_current: Path | None = None


class UnitConnection(sqlite3.Connection):
    """Do not wait for the disk, and end a cancelled write on closing.

    SQLite keeps a closed connection and its write lock for as long as a cursor refers to it.
    """

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self.execute("PRAGMA synchronous = OFF")

    def close(self) -> None:
        if self.in_transaction:
            self.rollback()
        super().close()


engine = create_async_engine(
    "sqlite+aiosqlite:///chosen/by/do_connect",
    connect_args={"factory": UnitConnection},
    max_overflow=-1,
)
TestSession = async_sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)


@event.listens_for(engine.sync_engine, "do_connect")
def _open_current_file(
    _dialect: object, _record: object, arguments: list[Any], _options: object
) -> None:
    arguments[0] = _current


@event.listens_for(engine.sync_engine, "handle_error")
def _warn_about_lock(context: ExceptionContext) -> None:
    if "database is locked" in str(context.original_exception):
        warnings.warn(f"another session held the write lock: {context.statement}", stacklevel=1)


def start_empty_database() -> None:
    """Give new connections a copy of the empty schema; earlier ones keep their own file."""
    global _current
    if not _empty.exists():
        _create_schema()
    if _current is not None:
        shutil.rmtree(_current.parent, ignore_errors=True)
    _current = Path(tempfile.mkdtemp(dir=_root)) / "unit.sqlite"
    shutil.copyfile(_empty, _current)


def _create_schema() -> None:
    from app.database import Base

    schema = create_engine(f"sqlite:///{_empty}", connect_args={"factory": UnitConnection})
    with schema.begin() as connection:
        connection.exec_driver_sql("PRAGMA journal_mode = WAL")
        Base.metadata.create_all(connection)
    schema.dispose()


@pytest.fixture
def concurrent_sqlite_sessions() -> None:
    """Kept for the tests that still ask for it: every session has its own connection now."""
