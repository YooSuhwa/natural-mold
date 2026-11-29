"""When an enrolled chat run counts as abandoned, and how often its owner must beat.

Only a direct API chat that holds a recovery owner (``owner_generation > 0``) is taken
over by another API process, so only it gets this shorter threshold. Every other run
keeps ``chat_run_stale_after_seconds``; a run a worker holds keeps its job lease.
"""

from __future__ import annotations

from datetime import datetime, timedelta

from app.config import settings
from app.models.conversation_run import utc_now_naive


def takeover_seconds() -> int:
    """Missed-heartbeat time after which another API process may take the run over."""
    return min(
        settings.chat_run_recovery_stale_after_seconds, settings.chat_run_stale_after_seconds
    )


def takeover_before(now: datetime | None = None) -> datetime:
    return (now or utc_now_naive()) - timedelta(seconds=takeover_seconds())


__all__ = ["takeover_before", "takeover_seconds"]
