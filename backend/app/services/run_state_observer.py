"""Observe committed changes to an executing run, including changes on another process."""

from __future__ import annotations

import asyncio
import logging
import time
import uuid
from collections.abc import Callable, Coroutine
from typing import Any

from app.database_errors import connection_lost
from app.jobs import wake
from app.services.cancel_deferred import finish_then_cancel

logger = logging.getLogger(__name__)
# Even a listener that passed its last echo can miss an individual notification.
_HEALTHY_CHECK_SECONDS = 1.0
_RECONNECT_SECONDS = 1.0


async def observe_run_state(
    run_id: uuid.UUID,
    poll: Callable[[], Coroutine[Any, Any, float | None]],
    *,
    poll_seconds: float,
) -> None:
    """Each fresh read returns the next heartbeat deadline, or None to stop."""
    deadline = time.monotonic() + poll_seconds
    reconnecting = False
    # Register before the initial check. A commit during a DB round trip leaves
    # the waiter signalled, so it performs another read without sleeping.
    with wake.Waiter(run_id) as changed:
        while True:
            if reconnecting:
                await asyncio.sleep(_RECONNECT_SECONDS)
            else:
                interval = wake.poll_seconds(poll_seconds, _HEALTHY_CHECK_SECONDS)
                await changed.wait(max(poll_seconds, min(interval, deadline - time.monotonic())))
            try:
                # Shutdown waits for an in-flight query before releasing its connection.
                next_deadline = await finish_then_cancel(poll())
            except Exception as error:
                if not connection_lost(error):
                    raise
                if not reconnecting:
                    logger.warning(
                        "run observation connection lost run_id=%s error=%s",
                        run_id,
                        type(error).__name__,
                    )
                reconnecting = True
                continue
            if next_deadline is None:
                return
            reconnecting = False
            deadline = next_deadline
