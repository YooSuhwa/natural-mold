"""ASGI entry point for the disposable 1:1 subscriber benchmark."""

import os
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

from admission import ReaderAdmission
from app.database import engine
from app.main import app as baseline_app
from sqlalchemy.util.queue import Empty

__all__ = ["app"]


def record_queue_waits(output: Path) -> None:
    """Measure the main engine's actual queue waits, excluding connect and ping."""
    pool = engine.sync_engine.pool
    # SQLAlchemy exposes checkout events only after waiting and opening a connection.
    queue = pool._pool  # type: ignore[attr-defined]  # noqa: SLF001
    get: Callable[..., Any] = queue.get
    # The owner starts a fresh directory for every API process. A line per pool
    # acquisition keeps admission and post-connect window boundaries exact.
    log = output.open("x", encoding="ascii", buffering=1)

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
            # A nonblocking miss lets QueuePool create an overflow connection.
            # Only waiting for a slot counts toward the queue wait histogram.
            ended = time.monotonic_ns()
            wait_ns = ended - started if waiting else 0
            log.write(f"[{ended},{wait_ns},{expired}]\n")

    queue.get = measured_get


pool_log = Path(os.environ["ROOMS_BASELINE_POOL_METRICS"])
record_queue_waits(pool_log)
app = ReaderAdmission(baseline_app, pool_log.with_name("admission.jsonl"))
