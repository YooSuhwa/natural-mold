"""Wait for a conversation run to reach a terminal status on the shared unit engine."""

from __future__ import annotations

import asyncio
import uuid

from app.models.conversation_run import ConversationRun
from app.services.conversation_run_worker import get_run_task_registry
from tests.conftest import TestSession


async def wait_for_run_status(
    run_id: str,
    status: str,
    *,
    timeout_seconds: float = 15.0,
) -> ConversationRun:
    loop = asyncio.get_running_loop()
    deadline = loop.time() + timeout_seconds
    task = get_run_task_registry().get(uuid.UUID(run_id))
    if task is not None:
        await asyncio.wait({task}, timeout=timeout_seconds)
    last_seen: str | None = None
    while loop.time() < deadline:
        async with TestSession() as db:
            run = await db.get(ConversationRun, uuid.UUID(run_id))
            if run is not None:
                last_seen = run.status
                if run.status == status:
                    return run
        await asyncio.sleep(0.01)
    raise AssertionError(f"timeout waiting for run {run_id} status={status}; last={last_seen}")
