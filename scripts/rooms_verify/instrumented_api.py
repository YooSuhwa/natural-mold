"""ASGI entry point for the disposable 1:1 subscriber benchmark."""

import os
from pathlib import Path

from admission import ReaderAdmission
from app.database import engine
from app.main import app as baseline_app
from pool_observation import observe_queue

__all__ = ["app"]


def record_queue_waits(output: Path) -> None:
    log = output.open("x", encoding="ascii", buffering=1)

    def record(ended: int, waited_ns: int, expired: int) -> None:
        log.write(f"[{ended},{waited_ns},{expired}]\n")

    observe_queue(engine.sync_engine.pool, record)


pool_log = Path(os.environ["ROOMS_BASELINE_POOL_METRICS"])
record_queue_waits(pool_log)
app = ReaderAdmission(baseline_app, pool_log.with_name("admission.jsonl"))
