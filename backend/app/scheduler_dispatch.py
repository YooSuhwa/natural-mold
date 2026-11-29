"""Poll the synchronous APScheduler job store off the ASGI loop; run async jobs on it."""

from __future__ import annotations

import asyncio
from datetime import datetime

from apscheduler.executors.asyncio import AsyncIOExecutor
from apscheduler.job import Job
from apscheduler.schedulers.background import BackgroundScheduler


class _ServingLoopExecutor(AsyncIOExecutor):
    def _do_submit_job(self, job: Job, run_times: list[datetime]) -> None:
        # AsyncIOExecutor creates tasks and owns its pending-futures set on the
        # serving loop. BackgroundScheduler submits from the job-store thread.
        self._eventloop.call_soon_threadsafe(super()._do_submit_job, job, run_times)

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
