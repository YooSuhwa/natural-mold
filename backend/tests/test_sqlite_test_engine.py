"""The unit suite's database: sessions are separate and every test starts empty."""

from __future__ import annotations

import asyncio
import threading
import uuid

import pytest
from sqlalchemy import func, select, text
from sqlalchemy.exc import OperationalError

from app.models.memory import UserMemorySettings
from tests.conftest import _clear_database
from tests.sqlite_test_engine import TestSession

COUNT = select(func.count()).select_from(UserMemorySettings)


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


async def test_a_cancelled_session_leaves_neither_a_lock_nor_a_row() -> None:
    """A read cancelled halfway leaves a cursor behind, and SQLite keeps the write lock with it."""
    reading, finish = threading.Event(), threading.Event()

    def hold() -> None:
        reading.set()
        finish.wait(5)

    async def write() -> None:
        async with TestSession() as session:
            session.add(UserMemorySettings(user_id=uuid.uuid4()))
            await session.flush()
            raw = await (await session.connection()).get_raw_connection()
            assert raw.driver_connection is not None
            await raw.driver_connection.create_function("hold", 0, hold)
            await session.execute(text("SELECT hold()"))

    task = asyncio.create_task(write())
    await asyncio.to_thread(reading.wait, 5)
    task.cancel()
    finish.set()
    with pytest.raises(asyncio.CancelledError):
        await task
    await _add_row()
    assert await _count_rows() == 1


async def test_a_writer_that_never_gets_its_turn_is_reported() -> None:
    async with TestSession() as first, TestSession() as second:
        first.add(UserMemorySettings(user_id=uuid.uuid4()))
        await first.flush()
        await second.execute(text("PRAGMA busy_timeout = 1"))
        second.add(UserMemorySettings(user_id=uuid.uuid4()))
        with (
            pytest.warns(UserWarning, match="INSERT INTO user_memory_settings"),
            pytest.raises(OperationalError, match="database is locked"),
        ):
            await second.flush()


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
