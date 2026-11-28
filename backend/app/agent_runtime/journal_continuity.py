"""Run-scoped journal commit timing and bounded retry continuity."""

from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from typing import Any

JOURNAL_GAP_BEFORE = "_moldy_journal_gap_before"
_COMMIT_INTERVAL = 0.20
_journal_run: ContextVar[str | None] = ContextVar("committed_stream_run", default=None)


@contextmanager
def committed_journal_scope(run_id: str, *, enabled: bool) -> Iterator[None]:
    """Bound commit latency for a run whose response follows the stored journal."""
    token = _journal_run.set(run_id if enabled else None)
    try:
        yield
    finally:
        _journal_run.reset(token)


def journal_commit_interval(run_id: str) -> float | None:
    return _COMMIT_INTERVAL if _journal_run.get() == run_id else None


def trim_journal_retry_buffer(events: list[dict[str, Any]], limit: int) -> int:
    """Drop the oldest events and annotate a persistence-only copy of the survivor."""
    if limit < 1:
        raise ValueError("The journal retry buffer must retain at least one event")
    overflow = len(events) - limit
    if overflow <= 0:
        return 0
    del events[:overflow]
    # The original dict can still belong to the live trace or broker.
    events[0] = {**events[0], JOURNAL_GAP_BEFORE: True}
    return overflow
