"""PostgreSQL row locks and attempt fencing for the durable conversation worker."""

import asyncio
import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import timedelta

import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from app.conversation_runs.site import CHAT_JOBS
from app.jobs import service
from app.models.job import Job
from tests.authz.unit_scope_fixture import unit_context
from tests.integration.test_conversation_queue_concurrency import (
    _postgres_session_factory,
    _seed_conversation,
)

pytestmark = pytest.mark.integration


async def test_reclaimed_lease_rejects_the_previous_attempt_even_for_the_same_worker_id() -> None:
    sessions, engine = _postgres_session_factory()
    try:
        user, _, _ = await _seed_conversation(sessions)
        job_type = f"test.reclaim.{uuid.uuid4().hex}"
        async with sessions() as db:
            job = await service.enqueue(
                db,
                unit_context(user),
                service.EnqueueRequest(job_type, {}, max_attempts=2),
                actor_id=user,
            )
            await db.commit()
            first = await service.claim(db, worker_id="same", types=(job_type,), lease={})
            assert first and first.job_id == job.id
        async with sessions() as replacement:
            row = await replacement.get(Job, job.id, with_for_update=True)
            assert row
            row.lease_until = service.now() - timedelta(seconds=1)
            await replacement.commit()
            row = await replacement.get(Job, job.id, with_for_update=True)
            assert row
            waiting = asyncio.Event()

            async def old_finish() -> bool:
                async with sessions() as old:
                    waiting.set()
                    return await service.succeed(old, job.id, "same", {}, attempt=first.attempt)

            pending = asyncio.create_task(old_finish())
            await waiting.wait()
            next_claim = await service.claim(
                replacement, worker_id="same", types=(job_type,), lease={}
            )
            assert next_claim and next_claim.attempt == first.attempt + 1
            assert not await asyncio.wait_for(pending, 30)
        async with sessions() as db:
            assert await service.heartbeat(db, job.id, "same", lease_seconds=30, attempt=1) is None
            assert not await service.canceled(db, job.id, "same", attempt=1)
            assert (
                await service.fail(
                    db, job.id, "same", code="old", message="", retry=False, attempt=1
                )
                is None
            )
            assert await service.succeed(db, job.id, "same", {"winner": 2}, attempt=2)
            final = await db.get(Job, job.id)
            assert final and final.result == {"winner": 2} and final.state == "succeeded"
    finally:
        await engine.dispose()


@contextmanager
def _heartbeat_check(run_job: str, stage: str) -> Iterator[None]:
    try:
        yield
    except (Exception, asyncio.CancelledError) as error:
        error.add_note(f"heartbeat check: {run_job} / {stage} / {type(error).__name__}")
        raise


class WorkerExitedBeforeSignalError(AssertionError):
    pass


async def _wait_for_signal(event: asyncio.Event, worker: asyncio.Task[None]) -> None:
    signal = asyncio.create_task(event.wait())
    try:
        await asyncio.wait((signal, worker), timeout=15, return_when=asyncio.FIRST_COMPLETED)
        if not event.is_set():
            if worker.done():
                worker.result()
                raise WorkerExitedBeforeSignalError
            raise TimeoutError
    finally:
        signal.cancel()
        await asyncio.gather(signal, return_exceptions=True)


async def _wait_for_blocked_heartbeat(blocker: AsyncSession) -> None:
    blocked = text(
        "SELECT count(*) FROM pg_locks "
        "WHERE NOT granted AND pg_backend_pid() = ANY(pg_blocking_pids(pid))"
    )
    async with asyncio.timeout(15):
        while True:
            if await blocker.scalar(blocked):
                return
            await asyncio.sleep(0.05)


def _skip_time(monkeypatch: pytest.MonkeyPatch, seconds: float) -> None:
    """Move the clock of the running event loop, which then fires every timer due by then."""
    loop = asyncio.get_running_loop()
    before = loop.time
    monkeypatch.setattr(loop, "time", lambda: before() + seconds)


@pytest.mark.parametrize("run_job", CHAT_JOBS)
async def test_a_blocked_database_heartbeat_cannot_extend_a_chat_lease_in_memory(
    monkeypatch: pytest.MonkeyPatch, run_job: str
) -> None:
    """The first job type loses its lease in real time, the others by moving the clock."""
    from dataclasses import replace

    from app.jobs import registry
    from app.jobs.context import JobContext
    from app.jobs.worker import Worker

    real_time = run_job == CHAT_JOBS[0]
    lease_seconds = 15 if real_time else 60
    with _heartbeat_check(run_job, "open database"):
        sessions, engine = _postgres_session_factory()
    try:
        with _heartbeat_check(run_job, "seed conversation and resolve worker"):
            user, _, _ = await _seed_conversation(sessions)
            worker = Worker(worker_id="blocked-heartbeat", maker=sessions, types=(run_job,))
            job_type = registry.get(run_job)
            assert job_type
        active, lost = asyncio.Event(), asyncio.Event()
        deadlines: list[float | None] = []

        async def running(context: JobContext) -> dict[str, bool]:
            active.set()
            await context.lease_lost.wait()
            deadlines.append(context.lease_deadline)
            lost.set()
            return {"lease_lost": True}

        monkeypatch.setitem(
            registry._TYPES,
            run_job,
            replace(job_type, handler=running, lease_seconds=lease_seconds),
        )
        async with sessions() as db, sessions() as blocker:
            with _heartbeat_check(run_job, "open both connections before starting the lease"):
                await db.connection()
                await blocker.connection()
            with _heartbeat_check(run_job, "persist running claim"):
                job = await service.enqueue(
                    db, unit_context(user), service.EnqueueRequest(run_job, {}), actor_id=user
                )
                job.state, job.attempts, job.locked_by = "running", 1, worker.worker_id
                until = service.now() + timedelta(seconds=lease_seconds)
                job.lease_until = until
                loop = asyncio.get_running_loop()
                claim = service.Claim(
                    job.id,
                    job.tenant_id,
                    job.org_id,
                    user,
                    run_job,
                    1,
                    loop.time() + lease_seconds,
                )
                await db.commit()
            with _heartbeat_check(run_job, "lock job row"):
                await blocker.get(Job, job.id, with_for_update=True)
            handler = asyncio.create_task(worker._run(claim))
            try:
                with _heartbeat_check(run_job, "wait for handler start"):
                    await _wait_for_signal(active, handler)
                if not real_time:
                    _skip_time(monkeypatch, lease_seconds / 3)
                with _heartbeat_check(run_job, "wait until the locked row blocks a heartbeat"):
                    await _wait_for_blocked_heartbeat(blocker)
                if not real_time:
                    assert not lost.is_set()
                    _skip_time(monkeypatch, claim.lease_deadline - loop.time())
                with _heartbeat_check(run_job, "wait for lease loss"):
                    await _wait_for_signal(lost, handler)
                    assert deadlines == [claim.lease_deadline]
                with _heartbeat_check(run_job, "wait for worker exit"):
                    await asyncio.wait_for(handler, 15)
                with _heartbeat_check(run_job, "read locked job"):
                    still_running = await blocker.get(Job, job.id)
                    assert still_running is not None
                with _heartbeat_check(run_job, "job must remain running"):
                    assert still_running.state == "running"
                with _heartbeat_check(run_job, "result must remain empty"):
                    assert not still_running.result
            finally:
                with _heartbeat_check(run_job, "release lock and drain worker"):
                    await blocker.rollback()
                    if not handler.done():
                        handler.cancel()
                        await asyncio.gather(handler, return_exceptions=True)
    finally:
        with _heartbeat_check(run_job, "dispose database engine"):
            await engine.dispose()


@pytest.mark.parametrize("skew_seconds", [-45, 45])
async def test_queue_timing_uses_postgres_time_on_a_skewed_host(
    monkeypatch: pytest.MonkeyPatch, skew_seconds: int
) -> None:
    from sqlalchemy import func, select

    from app.conversation_runs import site
    from app.models.job import JobWorker

    sessions, engine = _postgres_session_factory()
    try:
        user, _, _ = await _seed_conversation(sessions)
        key = f"test.clock.{uuid.uuid4().hex}"
        async with sessions() as db:
            clock = (await db.execute(select(func.clock_timestamp()))).scalar_one()
            monkeypatch.setattr(service, "now", lambda: clock + timedelta(seconds=skew_seconds))
            await service.record_worker(
                db, key, hostname="skew", types=(key,), started=service.now()
            )
            worker = await db.get(JobWorker, key)
            assert worker and abs((worker.heartbeat_at - clock).total_seconds()) < 20
            assert await site.worker_alive(db, key)
            worker.heartbeat_at = clock - timedelta(seconds=31)
            await db.commit()
            assert not await site.worker_alive(db, key)

            job = await service.enqueue(
                db, unit_context(user), service.EnqueueRequest(key, {}), actor_id=user
            )
            await db.commit()
            assert abs((job.run_after - clock).total_seconds()) < 20
            lease = await service.claim(db, worker_id=key, types=(key,), lease={key: 30})
            assert lease and lease.job_id == job.id
            assert 10 < lease.lease_deadline - asyncio.get_running_loop().time() <= 30
            await db.refresh(job)
            assert job.lease_until and 25 < (job.lease_until - clock).total_seconds() < 50
            assert (
                await service.heartbeat(db, job.id, key, lease_seconds=60, attempt=lease.attempt)
                is False
            )
            await db.refresh(job)
            assert job.lease_until and 55 < (job.lease_until - clock).total_seconds() < 80
            assert (
                await service.fail(
                    db, job.id, key, code="retry", message="", retry=True, attempt=lease.attempt
                )
                == "queued"
            )
            await db.refresh(job)
            assert 5 < (job.run_after - clock).total_seconds() < 30
    finally:
        await engine.dispose()


async def test_waiting_for_a_row_lock_past_lease_expiry_rejects_the_heartbeat() -> None:
    from sqlalchemy import func, select

    sessions, engine = _postgres_session_factory()
    try:
        user, _, _ = await _seed_conversation(sessions)
        key = f"test.expiry.{uuid.uuid4().hex}"
        async with sessions() as db:
            job = await service.enqueue(
                db, unit_context(user), service.EnqueueRequest(key, {}), actor_id=user
            )
            await db.commit()
            lease = await service.claim(db, worker_id=key, types=(key,), lease={key: 1})
            assert lease
        async with sessions() as blocker, sessions() as waiting:
            await blocker.get(Job, job.id, with_for_update=True)
            renewal = asyncio.create_task(
                service.heartbeat(waiting, job.id, key, lease_seconds=60, attempt=lease.attempt)
            )
            await blocker.execute(select(func.pg_sleep(1.2)))
            assert not renewal.done()
            await blocker.commit()
            assert await asyncio.wait_for(renewal, 30) is None
    finally:
        await engine.dispose()
