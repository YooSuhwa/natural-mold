"""The unit suite's SQLite database: a new file for every test, a connection for every session.

Each session has its own transaction, as on PostgreSQL: a rollback, an error or a cancellation in
one does not reach the others. SQLite still takes one writer at a time. A second one waits five
seconds and then fails, with a warning in its test.
"""

from __future__ import annotations

import asyncio
import atexit
import shutil
import sqlite3
import tempfile
import warnings
from collections.abc import Callable, Iterator
from contextlib import suppress
from functools import cache, partial
from pathlib import Path
from typing import Any

import aiosqlite
import pytest
from sqlalchemy import create_engine, event
from sqlalchemy.engine import Connection
from sqlalchemy.engine.interfaces import DBAPIConnection
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

_root = Path(tempfile.mkdtemp(prefix="moldy-unit-"))
atexit.register(shutil.rmtree, _root, ignore_errors=True)
_current: Path | None = None


class UnitConnection(sqlite3.Connection):
    """Do not wait for the disk, and end a cancelled write on closing.

    SQLite keeps a closed connection and its write lock for as long as a cursor has rows left.
    """

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self.execute("PRAGMA synchronous = OFF")

    def close(self) -> None:
        with suppress(sqlite3.ProgrammingError):
            self.rollback()
        super().close()


class UnitDriver(aiosqlite.Connection):
    """Stop once: SQLAlchemy may close a cancelled connection twice, and one would wait forever.

    https://github.com/omnilib/aiosqlite/issues/403
    """

    _stopped: asyncio.Future[Any] | None = None

    def stop(self) -> asyncio.Future[Any] | None:
        if self._running:
            self._stopped = super().stop()
        return self._stopped and asyncio.shield(self._stopped)

    async def _execute(self, function: Callable[..., Any], *args: Any, **kwargs: Any) -> Any:
        return await super()._execute(partial(_warn_when_locked, function), *args, **kwargs)


def _warn_when_locked(function: Callable[..., Any], *args: Any, **kwargs: Any) -> Any:
    """Warn in the connection's thread: a caller that has given up never sees the error."""
    try:
        return function(*args, **kwargs)
    except sqlite3.OperationalError as error:
        if "database is locked" in str(error):
            warnings.warn(f"another session held the write lock: {args[:1]}", stacklevel=1)
        raise


async def _connect() -> aiosqlite.Connection:
    assert _current is not None, "call start_empty_database() first"
    driver = UnitDriver(partial(sqlite3.connect, _current, factory=UnitConnection), 64)
    driver._thread.daemon = True
    return await driver


engine = create_async_engine(
    "sqlite+aiosqlite:///unit.sqlite", async_creator=_connect, max_overflow=-1
)
TestSession = async_sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)


def _begin_writing(connection: Connection) -> None:
    driver = connection.connection.driver_connection
    if driver is not None and not driver.in_transaction:
        connection.exec_driver_sql("BEGIN IMMEDIATE")


@event.listens_for(engine.sync_engine, "savepoint")
def _begin_before_savepoint(connection: Connection, _name: object) -> None:
    """A savepoint outside a transaction commits when it is released; on PostgreSQL none does."""
    _begin_writing(connection)


def _lock_for_update(
    connection: Connection, _cursor: object, _sql: str, _values: object, context: Any, _many: bool
) -> None:
    lock = getattr(getattr(context.compiled, "statement", None), "_for_update_arg", None)
    if lock is not None and not (lock.read or lock.nowait or lock.skip_locked):
        _begin_writing(connection)


def start_empty_database() -> None:
    """Give new connections a copy of the empty schema; earlier ones keep their own file."""
    global _current
    if _current is not None:
        shutil.rmtree(_current.parent, ignore_errors=True)
    _current = Path(tempfile.mkdtemp(dir=_root)) / "unit.sqlite"
    shutil.copyfile(_empty_database(), _current)


@cache
def _empty_database() -> Path:
    from app.database import Base

    path = _root / "empty.sqlite"
    schema = create_engine(f"sqlite:///{path}", connect_args={"factory": UnitConnection})
    with schema.begin() as connection:
        connection.exec_driver_sql("PRAGMA journal_mode = WAL")
        Base.metadata.create_all(connection)
    schema.dispose()
    return path


def _wait_a_minute(connection: DBAPIConnection, _record: Any, _proxy: Any) -> None:
    connection.cursor().execute("PRAGMA busy_timeout = 60000")


@pytest.fixture
def concurrent_sqlite_sessions() -> Iterator[None]:
    """For sessions that compete for a row: SQLite ignores FOR UPDATE, so take its write lock.

    They wait longer than five seconds: SQLite keeps no queue, so others can go first many times.
    Other tests do without the lock, because it also stops the sessions that use other rows.
    """
    event.listen(engine.sync_engine, "checkout", _wait_a_minute)
    event.listen(engine.sync_engine, "before_cursor_execute", _lock_for_update)
    yield
    event.remove(engine.sync_engine, "before_cursor_execute", _lock_for_update)
    event.remove(engine.sync_engine, "checkout", _wait_a_minute)
