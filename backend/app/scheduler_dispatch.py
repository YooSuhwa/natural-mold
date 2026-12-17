"""Poll the synchronous APScheduler job store off the ASGI loop; run async jobs on it."""

from __future__ import annotations

import asyncio
from contextvars import ContextVar
from datetime import datetime

from apscheduler.executors.asyncio import AsyncIOExecutor
from apscheduler.job import Job
from apscheduler.schedulers.background import BackgroundScheduler

# Trigger jobs coalesce to one occurrence. call_soon_threadsafe copies this context
# into the serving loop without changing the persisted job signature.
scheduled_instant: ContextVar[datetime | None] = ContextVar("scheduled_instant", default=None)


class _ServingLoopExecutor(AsyncIOExecutor):
    def _do_submit_job(self, job: Job, run_times: list[datetime]) -> None:
        scheduled = run_times[0] if job.id.startswith("trigger_") and len(run_times) == 1 else None
        token = scheduled_instant.set(scheduled)
        try:
            self._eventloop.call_soon_threadsafe(super()._do_submit_job, job, run_times)
        finally:
            scheduled_instant.reset(token)

    def shutdown(self, wait: bool = True) -> None:
        self._eventloop.call_soon_threadsafe(super().shutdown, wait)


class ServingScheduler(BackgroundScheduler):
    def start(
        self, paused: bool = False, *, event_loop: asyncio.AbstractEventLoop | None = None
    ) -> None:
        self._eventloop = event_loop or asyncio.get_running_loop()
        super().start(paused=paused)

    def _create_default_executor(self) -> AsyncIOExecutor:
        return _ServingLoopExecutor()
