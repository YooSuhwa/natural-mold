"""A scheduler leadership check that cannot reach the database.

It fences the local scheduler and is tried again. It shares the serving lifetime's task
group, so it must never end that lifetime (and with it the checkpointer under requests
that are still running).
"""

from __future__ import annotations

import asyncio
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock

import anyio
import pytest

from app.config import settings


class _FastAnyio:
    """``anyio`` whose sleep only yields, for the leadership monitor's interval."""

    async def sleep(self, _seconds: float) -> None:
        await asyncio.sleep(0.01)

    def __getattr__(self, name: str) -> Any:
        return getattr(anyio, name)


@pytest.mark.asyncio
async def test_leader_acquisition_stays_a_nonleader_when_the_database_refuses_connections(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import app.scheduler as scheduler

    # The driver raises this before SQLAlchemy can wrap it.
    postgres_engine = SimpleNamespace(
        dialect=SimpleNamespace(name="postgresql"),
        connect=AsyncMock(side_effect=ConnectionRefusedError("connect call failed")),
    )
    monkeypatch.setattr(scheduler, "engine", postgres_engine)
    monkeypatch.setattr(scheduler, "_scheduler_leader_connection", None)

    assert await scheduler.try_acquire_scheduler_leader() is False
    assert scheduler._scheduler_leader_connection is None


@pytest.mark.asyncio
async def test_leader_health_and_release_tolerate_a_connection_closed_under_them(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import app.scheduler as scheduler

    connection = AsyncMock()
    connection.execute.side_effect = ConnectionResetError("connection reset by peer")
    connection.close.side_effect = BrokenPipeError("broken pipe")
    monkeypatch.setattr(
        scheduler, "engine", SimpleNamespace(dialect=SimpleNamespace(name="postgresql"))
    )
    monkeypatch.setattr(scheduler, "_scheduler_leader_connection", connection)

    assert await scheduler.scheduler_leader_is_healthy() is False
    assert scheduler._scheduler_leader_connection is None
    # Never back into the pool: a live session there would keep the advisory lock.
    connection.invalidate.assert_awaited_once()

    monkeypatch.setattr(scheduler, "_scheduler_leader_connection", connection)
    await scheduler.release_scheduler_leader()
    assert scheduler._scheduler_leader_connection is None


@pytest.mark.asyncio
async def test_a_failed_leadership_check_fences_the_scheduler_and_is_tried_again(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import app.scheduler_runtime as runtime

    calls: list[str] = []
    recovered = anyio.Event()

    async def maintain() -> bool:
        calls.append("check")
        if calls.count("check") == 1:
            raise ConnectionRefusedError("connect call failed")
        if calls.count("check") == 2:
            raise RuntimeError("driver error while reconnecting")
        recovered.set()
        return True

    async def release() -> None:
        calls.append("release")
        if calls.count("release") == 2:
            raise ConnectionResetError("already gone")

    monkeypatch.setattr(runtime, "maintain_scheduler_leadership", maintain)
    monkeypatch.setattr(runtime, "stop_scheduler", lambda: calls.append("stop"))
    monkeypatch.setattr(runtime, "release_scheduler_leader", release)
    monkeypatch.setattr(settings, "scheduler_leadership_poll_seconds", 0.0)
    monkeypatch.setattr(runtime, "anyio", _FastAnyio())

    async with anyio.create_task_group() as tasks:
        tasks.start_soon(runtime._monitor_scheduler_leadership)
        with anyio.fail_after(2):
            await recovered.wait()
        tasks.cancel_scope.cancel()

    assert calls[:7] == ["check", "stop", "release", "check", "stop", "release", "check"]


@pytest.mark.asyncio
async def test_serving_survives_a_leadership_check_that_loses_its_connection(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The check runs beside the serving lifetime: its failure must not end that."""
    import app.scheduler_runtime as runtime

    checks = 0
    failed = anyio.Event()

    async def maintain() -> bool:
        nonlocal checks
        checks += 1
        if checks > 1:
            failed.set()
            raise ConnectionRefusedError("connect call failed")
        return True

    monkeypatch.setattr(runtime, "maintain_scheduler_leadership", maintain)
    monkeypatch.setattr(runtime, "stop_scheduler", lambda: None)
    monkeypatch.setattr(runtime, "release_scheduler_leader", AsyncMock())
    monkeypatch.setattr(settings, "scheduler_leadership_poll_seconds", 0.0)
    monkeypatch.setattr(runtime, "anyio", _FastAnyio())

    async with runtime.scheduler_leadership_runtime():
        with anyio.fail_after(2):
            await failed.wait()
        await asyncio.sleep(0.05)
        served = True

    assert served and checks > 2


@pytest.mark.asyncio
async def test_a_leader_session_whose_query_failed_is_discarded_with_its_lock(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The socket lives (a cancelled statement): returned to the pool, the session would
    keep the lock and no process could become leader."""
    from sqlalchemy.exc import OperationalError

    import app.scheduler as scheduler

    connection = AsyncMock()
    connection.execute.side_effect = OperationalError(
        "select", {}, Exception("canceling statement due to statement timeout")
    )
    monkeypatch.setattr(
        scheduler, "engine", SimpleNamespace(dialect=SimpleNamespace(name="postgresql"))
    )
    monkeypatch.setattr(scheduler, "_scheduler_leader_connection", connection)

    assert await scheduler.scheduler_leader_is_healthy() is False

    assert connection.method_calls[-2:] == [("invalidate", (), {}), ("close", (), {})]


@pytest.mark.asyncio
async def test_a_check_that_keeps_failing_is_reported_as_an_error(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    import logging

    import app.scheduler_runtime as runtime

    checks = 0
    enough = anyio.Event()

    async def maintain() -> bool:
        nonlocal checks
        checks += 1
        if checks > 4:
            enough.set()
            return True
        raise KeyError("a schedule that cannot be read")

    monkeypatch.setattr(runtime, "maintain_scheduler_leadership", maintain)
    monkeypatch.setattr(runtime, "stop_scheduler", lambda: None)
    monkeypatch.setattr(runtime, "release_scheduler_leader", AsyncMock())
    monkeypatch.setattr(runtime, "anyio", _FastAnyio())

    with caplog.at_level(logging.WARNING, logger="app.scheduler_runtime"):
        async with anyio.create_task_group() as tasks:
            tasks.start_soon(runtime._monitor_scheduler_leadership)
            with anyio.fail_after(2):
                await enough.wait()
            tasks.cancel_scope.cancel()

    levels = [record.levelno for record in caplog.records if "leadership check" in record.message]
    assert levels[:4] == [logging.WARNING, logging.WARNING, logging.ERROR, logging.ERROR]
