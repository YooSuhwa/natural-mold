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
from uuid import uuid4

from sqlalchemy import event, text
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import Session, SessionTransaction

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
    """Collect keys per savepoint. Only committed savepoints join the outer transaction."""
    sync = db.sync_session
    groups: dict[SessionTransaction, set[str]]
    if _PENDING in sync.info:
        groups = sync.info[_PENDING]
    else:
        groups = sync.info[_PENDING] = {}

        def before_commit(session: Session) -> None:
            root = session.get_transaction()
            if root is None or session.in_nested_transaction():
                return
            keys = groups.get(root)
            if keys:
                # Bypass ORM autoflush; the notification and pending writes commit together.
                session.connection().execute(
                    text(
                        "SELECT pg_notify(:channel, key) FROM unnest(CAST(:keys AS text[])) AS key"
                    ),
                    {"channel": CHANNEL, "keys": sorted(keys)},
                )

        def committed(session: Session) -> None:
            child = session.get_nested_transaction()
            if child is not None and child.parent is not None:
                if keys := groups.get(child):
                    groups.setdefault(child.parent, set()).update(keys)
            elif local and (root := session.get_transaction()) is not None:
                for key in groups.get(root, ()):
                    wake_here(key)

        def ended(_session: Session, transaction: SessionTransaction) -> None:
            groups.pop(transaction, None)

        local = not database.is_postgres(db)
        if not local:
            event.listen(sync, "before_commit", before_commit)
        event.listen(sync, "after_commit", committed)
        event.listen(sync, "after_transaction_end", ended)
    transaction = sync.get_nested_transaction() or sync.get_transaction() or sync.begin()
    return groups.setdefault(transaction, set())


async def announce(db: AsyncSession, key: object) -> None:
    """Wake the readers of ``key`` when the caller's transaction commits."""
    _pending(db).add(str(key))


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
        # Detaching releases the pool slot and closes this physical connection at context exit.
        await connection.run_sync(lambda conn: conn.detach())
        echoed = asyncio.Event()
        terminated = asyncio.Event()
        probe = ""

        def disconnected(_connection: Any) -> None:
            terminated.set()
            echoed.set()

        def received(_connection: Any, _pid: int, _channel: str, payload: str) -> None:
            if payload == probe:
                echoed.set()
            elif not payload.startswith(KEEPALIVE):
                wake_here(payload)

        driver.add_termination_listener(disconnected)
        try:
            await asyncio.wait_for(driver.add_listener(CHANNEL, received), _ECHO_SECONDS)
            while True:
                # The listener counts as up only while its own notification comes back: a
                # pooler that does not forward LISTEN, or a half-open connection, must
                # not slow the readers' timers.
                probe = f"{KEEPALIVE}:{uuid4().hex}"
                echoed.clear()
                await asyncio.wait_for(
                    driver.execute("SELECT pg_notify($1, $2)", CHANNEL, probe),
                    _ECHO_SECONDS,
                )
                await asyncio.wait_for(echoed.wait(), _ECHO_SECONDS)
                if terminated.is_set():
                    return
                _listening = True
                try:
                    await asyncio.wait_for(terminated.wait(), _KEEPALIVE_SECONDS)
                except TimeoutError:
                    continue
                return
        finally:
            _listening = False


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
