"""Measure actual SQLAlchemy pool queue waits, excluding connect and ping time."""

import time
from collections.abc import Callable
from typing import Any

from sqlalchemy.util.queue import Empty


def observe_queue(pool: Any, record: Callable[[int, int, int], None]) -> None:
    queue = pool._pool  # noqa: SLF001 -- checkout events occur after both wait and connection.
    get = queue.get

    def measured_get(block: bool = True, timeout: float | None = None) -> Any:
        waiting = block and queue.empty()
        started = time.monotonic_ns() if waiting else 0
        expired = 0
        try:
            return get(block, timeout)
        except Empty:
            expired = int(waiting)
            raise
        finally:
            ended = time.monotonic_ns()
            record(ended, ended - started if waiting else 0, expired)

    queue.get = measured_get
