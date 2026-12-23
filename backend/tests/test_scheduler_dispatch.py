"""A blocked synchronous job store leaves the serving loop available to run requests."""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime
from threading import Event

import pytest
from apscheduler.job import Job
from apscheduler.jobstores.memory import MemoryJobStore

from app.scheduler_dispatch import ServingScheduler


@pytest.mark.asyncio
async def test_slow_job_store_leaves_serving_loop_free_and_dispatches_on_that_loop() -> None:
    entered, release = Event(), Event()
    owner = asyncio.get_running_loop()
    observed = owner.create_future()

    class SlowStore(MemoryJobStore):
        def get_due_jobs(self, now: datetime) -> list[Job]:
            entered.set()
            if not release.wait(30):
                raise TimeoutError("serving loop did not answer while the job store was reading")
            return super().get_due_jobs(now)

    async def observe_loop() -> None:
        observed.set_result(asyncio.get_running_loop())

    scheduler = ServingScheduler(jobstores={"default": SlowStore()})
    scheduler.add_job(observe_loop, "date", run_date=datetime.now(UTC), misfire_grace_time=10)
    try:
        await asyncio.to_thread(scheduler.start, event_loop=owner)
        assert await asyncio.to_thread(entered.wait, 30)
        release.set()
        assert await asyncio.wait_for(observed, 2) is owner
    finally:
        release.set()
        if scheduler.running:
            await asyncio.to_thread(scheduler.shutdown, wait=False)


async def test_due_time_is_task_local_and_independent_of_dispatch_delay():
    from datetime import timedelta

    from app.scheduler_dispatch import scheduled_instant

    owner = asyncio.get_running_loop()
    seen = {}
    done = asyncio.Event()
    due = datetime.now(UTC) - timedelta(seconds=2)

    async def observe(key):
        await asyncio.sleep(0)
        seen[key] = scheduled_instant.get()
        if len(seen) == 3:
            done.set()

    scheduler = ServingScheduler()
    for name, delay in (("trigger_one", 0), ("trigger_two", 1), ("other", 0)):
        scheduler.add_job(
            observe,
            "date",
            run_date=due + timedelta(seconds=delay),
            args=[name],
            id=name,
            coalesce=True,
            misfire_grace_time=20,
        )
    try:
        await asyncio.to_thread(scheduler.start, event_loop=owner)
        await asyncio.wait_for(done.wait(), 5)
        assert seen == {
            "trigger_one": due,
            "trigger_two": due + timedelta(seconds=1),
            "other": None,
        }
        assert scheduled_instant.get() is None
    finally:
        if scheduler.running:
            await asyncio.to_thread(scheduler.shutdown, wait=False)
