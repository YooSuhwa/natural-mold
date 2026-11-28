"""Wake whoever waits on a key (a conversation, the job queue) when a writer commits.

A wake is a hint and nothing else: it names a key, never data, and every reader answers
it by reading the database again through its own authorized query. Readers also wake on
a timer, so a wake that never arrives (the listening connection dropped, a pooler that
does not forward ``LISTEN``, another dialect) costs latency, never correctness.

On PostgreSQL the writer calls ``pg_notify`` inside its transaction, so the wake is sent
at commit and reaches every API and worker process that listens. Elsewhere the wake
stays inside this process and is sent after the commit.
"""

from __future__ import annotations

import asyncio
import logging
from types import TracebackType
from typing import Any, Final

from sqlalchemy import event, text
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import Session

from app import database

logger = logging.getLogger(__name__)
CHANNEL: Final = "moldy_wake"
KEEPALIVE: Final = "_keepalive"
_PENDING: Final = "pending_wakes"
_RETRY_SECONDS: Final = 5.0
_KEEPALIVE_SECONDS: Final = 30.0
_ECHO_SECONDS: Final = 10.0

_waiters: dict[str, set[asyncio.Event]] = {}
_listener: asyncio.Task[None] | None = None
_listening = False


def job_key(job_id: object) -> str:
    return f"job:{job_id}"


def queue_key(job_type: str) -> str:
    """Woken when a job of this type is enqueued: only the workers that take it claim."""
    return f"jobs:{job_type}"


def listening() -> bool:
    """Wakes from other processes arrive right now."""
    return _listening


def poll_seconds(unheard: float, heard: float) -> float:
    """How long a reader sleeps between reads: ``heard`` while wakes arrive."""
    return heard if _listening else unheard


def wake_here(key: object) -> None:
    """Wake this process's readers of ``key`` now (no transaction involved)."""
    for flag in _waiters.get(str(key), ()):
        flag.set()


def _wake_all() -> None:
    for group in _waiters.values():
        for flag in group:
            flag.set()


def _pending(db: AsyncSession) -> set[str]:
    """Keys announced in the open transaction (one wake per key and commit)."""
    keys = db.info.get(_PENDING)
    if keys is not None:
        return keys
    keys = db.info[_PENDING] = set()
    local = not database.is_postgres(db)

    # Both events also fire when a savepoint ends: only the outermost transaction counts.
    def committed(session: Session) -> None:
        if session.in_nested_transaction():
            return
        if local:
            for key in keys:
                wake_here(key)
        keys.clear()

    def rolled_back(session: Session) -> None:
        if not session.in_nested_transaction():
            keys.clear()

    event.listen(db.sync_session, "after_commit", committed)
    event.listen(db.sync_session, "after_rollback", rolled_back)
    return keys


async def announce(db: AsyncSession, key: object) -> None:
    """Wake the readers of ``key`` when the caller's transaction commits."""
    name = str(key)
    keys = _pending(db)
    if name in keys:
        return
    keys.add(name)
    if database.is_postgres(db):
        await db.execute(
            text("SELECT pg_notify(:channel, :key)"), {"channel": CHANNEL, "key": name}
        )


class Waiter:
    """Registered before the first read, so a commit between read and sleep still wakes."""

    def __init__(self, *keys: object) -> None:
        self.keys = tuple(str(key) for key in keys)
        self._flag = asyncio.Event()

    def __enter__(self) -> Waiter:
        for key in self.keys:
            _waiters.setdefault(key, set()).add(self._flag)
        return self

    def __exit__(
        self,
        kind: type[BaseException] | None,
        error: BaseException | None,
        trace: TracebackType | None,
    ) -> None:
        for key in self.keys:
            group = _waiters.get(key)
            if group is not None:
                group.discard(self._flag)
                if not group:
                    _waiters.pop(key, None)

    async def wait(self, seconds: float) -> bool:
        """Sleep until a key is announced or ``seconds`` pass. True when woken."""
        try:
            await asyncio.wait_for(self._flag.wait(), max(seconds, 0.0))
        except TimeoutError:
            return False
        finally:
            self._flag.clear()
        return True


async def wait(key: object, seconds: float) -> bool:
    with Waiter(key) as waiter:
        return await waiter.wait(seconds)


async def _hold_listener() -> None:
    """One listening connection, until it fails. Sets ``_listening`` while it works."""
    global _listening
    async with database.engine.connect() as connection:
        raw = await connection.get_raw_connection()
        driver: Any = raw.driver_connection
        echoed = asyncio.Event()

        def received(_connection: Any, _pid: int, _channel: str, payload: str) -> None:
            if payload == KEEPALIVE:
                echoed.set()
            else:
                wake_here(payload)

        await driver.add_listener(CHANNEL, received)
        try:
            while True:
                # The listener counts as up only while its own notification comes back: a
                # pooler that does not forward LISTEN, or a half-open connection, must
                # not slow the readers' timers.
                echoed.clear()
                await asyncio.wait_for(
                    driver.execute("SELECT pg_notify($1, $2)", CHANNEL, KEEPALIVE),
                    _ECHO_SECONDS,
                )
                await asyncio.wait_for(echoed.wait(), _ECHO_SECONDS)
                _listening = True
                await asyncio.sleep(_KEEPALIVE_SECONDS)
        finally:
            _listening = False
            # The connection goes back to the pool: it must not keep listening.
            await connection.invalidate()


async def _listen() -> None:
    while True:
        try:
            await _hold_listener()
        except asyncio.CancelledError:
            raise
        except Exception:  # noqa: BLE001 - any failure means "no wakes for now", readers poll
            logger.warning("Run wake listener stopped; readers poll until it returns")
        _wake_all()  # whatever was announced during the gap is read now
        await asyncio.sleep(_RETRY_SECONDS)


def start() -> None:
    """Start this process's listener (PostgreSQL only): the API and each worker, at startup."""
    global _listener
    if database.engine.dialect.name != "postgresql":
        return
    loop = asyncio.get_running_loop()
    if _listener is not None and not _listener.done() and _listener.get_loop() is loop:
        return
    _listener = loop.create_task(_listen(), name="wake-listener")


async def close() -> None:
    global _listener
    task, _listener = _listener, None
    if task is None or task.done() or task.get_loop() is not asyncio.get_running_loop():
        return
    task.cancel()
    await asyncio.gather(task, return_exceptions=True)
