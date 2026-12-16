"""Observe committed changes to an executing run, including changes on another process."""

from __future__ import annotations

import asyncio
import logging
import time
import uuid
from collections.abc import Callable, Coroutine
from typing import Any

from app.database_errors import connection_lost, connection_out_of_step
from app.jobs import wake
from app.services.cancel_deferred import finish_then_cancel

logger = logging.getLogger(__name__)
_HEALTHY_CHECK_SECONDS = 1.0
_RECONNECT_SECONDS = 1.0


async def observe_run_state(
    run_id: uuid.UUID,
    poll: Callable[[], Coroutine[Any, Any, float | None]],
    *,
    poll_seconds: float,
) -> None:
    """Each fresh read returns the next heartbeat deadline, or None to stop. A read is safe
    to run again, so a connection that was lost or is out of step is retried."""
    deadline = time.monotonic() + poll_seconds
    reconnecting = False
    with wake.Waiter(run_id) as changed:
        while True:
            if reconnecting:
                await asyncio.sleep(_RECONNECT_SECONDS)
            else:
                interval = wake.poll_seconds(poll_seconds, _HEALTHY_CHECK_SECONDS)
                await changed.wait(max(poll_seconds, min(interval, deadline - time.monotonic())))
            try:
                next_deadline = await finish_then_cancel(poll())
            except Exception as error:
                if not (connection_lost(error) or connection_out_of_step(error)):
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
