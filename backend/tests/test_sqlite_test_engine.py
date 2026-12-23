"""The unit suite's database: sessions are separate and every test starts empty."""

from __future__ import annotations

import asyncio
import sqlite3
import threading
import uuid

import anyio
import pytest
from sqlalchemy import func, select, text
from sqlalchemy.exc import OperationalError

from app.models.memory import UserMemorySettings
from tests.conftest import _clear_database
from tests.sqlite_test_engine import TestSession, UnitConnection

pytestmark = pytest.mark.filterwarnings("error::pytest.PytestUnhandledThreadExceptionWarning")
COUNT = select(func.count()).select_from(UserMemorySettings)
HOLD = "WITH held AS (SELECT hold()) SELECT * FROM held"


async def _add_row() -> None:
    async with TestSession() as session:
        session.add(UserMemorySettings(user_id=uuid.uuid4()))
        await session.commit()


async def _count_rows() -> int:
    async with TestSession() as session:
        return (await session.execute(COUNT)).scalar_one()


async def test_a_session_neither_sees_nor_undoes_the_open_transaction_of_another() -> None:
    async with TestSession() as writer, TestSession() as reader:
        writer.add(UserMemorySettings(user_id=uuid.uuid4()))
        await writer.flush()
        assert await reader.scalar(COUNT) == 0
        await reader.rollback()
        await writer.commit()
    assert await _count_rows() == 1


async def test_queries_run_on_the_event_loop_and_everything_else_on_the_thread() -> None:
    """Fails if aiosqlite stops using the private method that the test driver replaces."""
    loop = threading.get_ident()
    on_loop: dict[str, bool] = {}
    async with TestSession() as session:
        raw = await (await session.connection()).get_raw_connection()
        assert raw.driver_connection is not None
        await raw.driver_connection.set_trace_callback(
            lambda sql: on_loop.update({sql.split()[0]: threading.get_ident() == loop})
        )
        session.add(UserMemorySettings(user_id=uuid.uuid4()))
        assert await session.scalar(COUNT) == 1
        await session.commit()
    assert on_loop == {"BEGIN": False, "INSERT": False, "SELECT": True, "COMMIT": False}


async def test_a_query_gives_other_tasks_a_turn() -> None:
    """Otherwise a task that repeats a query until another one is done would never see it done."""
    other = asyncio.Event()
    async with TestSession() as session:
        await session.scalar(COUNT)
        asyncio.get_running_loop().call_soon(other.set)
        await session.scalar(COUNT)
        assert other.is_set()


async def test_a_query_waits_for_the_statement_that_a_cancelled_task_left_running() -> None:
    running, finish = threading.Event(), threading.Event()

    def hold() -> None:
        running.set()
        finish.wait(30)

    async with TestSession() as session:
        driver = (await (await session.connection()).get_raw_connection()).driver_connection
        assert driver is not None
        await driver.create_function("hold", 0, hold)
        holding = asyncio.create_task(driver.execute_fetchall(HOLD))
        await asyncio.to_thread(running.wait, 30)
        holding.cancel()
        query = asyncio.create_task(driver.execute("SELECT 1"))
        done, _ = await asyncio.wait({query}, timeout=0.2)
        finish.set()
        assert not done
        assert await (await query).fetchone() == (1,)


async def test_a_cancelled_session_leaves_neither_a_lock_nor_a_row() -> None:
    """A query cancelled halfway leaves a cursor behind, and SQLite keeps the write lock with it."""
    reading, finish = threading.Event(), threading.Event()

    def hold() -> None:
        reading.set()
        finish.wait(30)

    async def write() -> None:
        async with TestSession() as session:
            session.add(UserMemorySettings(user_id=uuid.uuid4()))
            await session.flush()
            raw = await (await session.connection()).get_raw_connection()
            assert raw.driver_connection is not None
            await raw.driver_connection.create_function("hold", 0, hold)
            await session.execute(text(HOLD))

    task = asyncio.create_task(write())
    await asyncio.to_thread(reading.wait, 30)
    task.cancel()
    finish.set()
    with pytest.raises(asyncio.CancelledError):
        await task
    await _add_row()
    assert await _count_rows() == 1


def test_an_event_loop_ends_after_a_waiting_writer_was_cancelled() -> None:
    async def cancel_a_waiting_writer() -> None:
        async with TestSession() as first:
            first.add(UserMemorySettings(user_id=uuid.uuid4()))
            await first.flush()
            with anyio.move_on_after(0.5):
                await _add_row()

    loop = threading.Thread(target=asyncio.run, args=(cancel_a_waiting_writer(),), daemon=True)
    loop.start()
    loop.join(30)
    assert not loop.is_alive()


def test_a_connection_may_be_closed_twice() -> None:
    """SQLAlchemy does it to a cancelled connection, and sqlite3 allows it."""
    connection = sqlite3.connect(":memory:", factory=UnitConnection)
    connection.close()
    connection.close()


async def test_a_savepoint_belongs_to_the_transaction_of_its_session() -> None:
    async with TestSession() as session:
        async with session.begin_nested():
            session.add(UserMemorySettings(user_id=uuid.uuid4()))
        await session.rollback()
    assert await _count_rows() == 0


async def test_for_update_waits_until_the_first_session_commits(
    concurrent_sqlite_sessions: None,
) -> None:
    """Product code locks a row, reads the highest number and adds one."""
    row = select(UserMemorySettings).with_for_update()
    await _add_row()
    async with TestSession() as first, TestSession() as second:
        held = (await first.scalars(row)).one()
        waiting = asyncio.create_task(second.scalars(row))
        done, _ = await asyncio.wait({waiting}, timeout=0.2)
        assert not done
        held.memory_write_policy = "off"
        await first.commit()
        assert (await waiting).one().memory_write_policy == "off"


async def test_competing_sessions_wait_a_minute_on_any_connection(
    request: pytest.FixtureRequest,
) -> None:
    """Also on one that other test setup opened first; five seconds were too short for them."""
    await _count_rows()
    request.getfixturevalue("concurrent_sqlite_sessions")
    async with TestSession() as session:
        assert await session.scalar(text("PRAGMA busy_timeout")) == 60_000


@pytest.mark.parametrize("gives_up", [False, True])
async def test_a_writer_that_never_gets_its_turn_is_reported(gives_up: bool) -> None:
    """Product code often gives up before SQLite does, and then drops the error."""
    waiting = threading.Event()
    async with TestSession() as first, TestSession() as second:
        first.add(UserMemorySettings(user_id=uuid.uuid4()))
        await first.flush()
        await second.execute(text("PRAGMA busy_timeout = 200"))
        raw = await (await second.connection()).get_raw_connection()
        assert raw.driver_connection is not None
        await raw.driver_connection.set_trace_callback(lambda _sql: waiting.set())
        second.add(UserMemorySettings(user_id=uuid.uuid4()))

        async def write() -> None:
            writing = asyncio.create_task(second.flush())
            await asyncio.to_thread(waiting.wait, 30)
            if gives_up:
                writing.cancel()
            await writing

        with (
            pytest.warns(UserWarning, match="held the write lock: .*INSERT INTO user_memory"),
            pytest.raises((OperationalError, asyncio.CancelledError)),
        ):
            await write()


async def test_a_session_left_open_keeps_the_file_of_its_own_test() -> None:
    """The next file needs a new name, because SQLite finds a write-ahead log by name."""
    name = text("SELECT file FROM pragma_database_list")
    async with TestSession() as late:
        old = await late.scalar(name)
        await _clear_database()
        async with TestSession() as session:
            assert await session.scalar(name) != old
        late.add(UserMemorySettings(user_id=uuid.uuid4()))
        await late.commit()
    assert await _count_rows() == 0


_left_running: list[asyncio.Task[None]] = []


@pytest.mark.parametrize("turn", [1, 2])
async def test_nothing_of_one_test_reaches_the_next(turn: int) -> None:
    """Each turn ends with a row, an open write and a task that writes once more when it stops."""
    writing = asyncio.Event()

    async def write_until_stopped() -> None:
        try:
            async with TestSession() as session:
                session.add(UserMemorySettings(user_id=uuid.uuid4()))
                await session.flush()
                writing.set()
                await asyncio.Event().wait()
        finally:
            await _add_row()

    assert await _count_rows() == 0, turn
    await _add_row()
    _left_running.append(asyncio.create_task(write_until_stopped()))
    await writing.wait()
