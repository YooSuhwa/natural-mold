"""Leader handoff and pool starvation under the application role on PostgreSQL."""

import asyncio
import os
import re
import sys
from uuid import UUID

import pytest
from sqlalchemy import select, text
from sqlalchemy.exc import TimeoutError as PoolTimeoutError
from sqlalchemy.ext.asyncio import AsyncEngine, async_sessionmaker, create_async_engine
from sqlalchemy.pool import QueuePool

from app.config import settings
from app.database import tenant_session
from app.models.skill_evaluation import SkillEvaluationRun
from app.services import skill_evaluation_worker as runtime
from app.services import skill_evaluation_worker_leader as leadership
from app.services.skill_evaluation_worker import SkillEvaluationWorker
from tests.authz.unit_scope_fixture import unit_context
from tests.conftest import TEST_USER_ID, TestSession
from tests.integration.recovery_timing import RecoveryTiming
from tests.integration.test_skill_evaluation_workers_pg import Lane
from tests.integration.test_skill_evaluation_workers_pg import lane as lane


@pytest.fixture
async def workers(lane, monkeypatch, request):
    size = getattr(request, "param", 5)
    await lane.sessions.kw["bind"].dispose()
    pool = create_async_engine(lane.sessions.kw["bind"].url, pool_size=size, max_overflow=0)
    monkeypatch.setitem(lane.sessions.kw, "bind", pool)
    monkeypatch.setattr(runtime, "async_session", lane.sessions)
    monkeypatch.setattr(leadership, "engine", pool)
    monkeypatch.setattr("app.services.skill_usage_service.async_session", lane.sessions)
    monkeypatch.setattr(leadership, "_leader_connection", None)
    leader = SkillEvaluationWorker(max_concurrent=2)
    try:
        yield leader, pool
    finally:
        lane.release.set()
        await lane.router.stop()
        await leader.stop()
        await pool.dispose()


async def wait_for_state(lane, job, expected):
    """Watch as the owner: polling the API would take connections from the workers' pool."""
    stored = select(SkillEvaluationRun.status).filter_by(id=job[1])
    async with asyncio.timeout(30), TestSession() as owner:
        while (status := await owner.scalar(stored)) != expected:
            assert status in {"queued", "running", "grading"}
            await asyncio.sleep(0.05)
    assert await lane.poll(job) == expected


@pytest.mark.parametrize("end", ["shutdown", "disconnect", "busy"])
async def test_standby_takes_over_without_restart(lane, workers, monkeypatch, end):
    leader, pool = workers
    campaign = SkillEvaluationWorker._campaign

    async def only_the_standby(worker, stopping):
        """A leader that lost its connection may win again, and then the standby never leads."""
        await (stopping.wait() if worker is leader else campaign(worker, stopping))

    monkeypatch.setattr(SkillEvaluationWorker, "_campaign", only_the_standby)
    if end == "busy":
        leader.max_concurrent = 1
        lane.release.clear()
        active = await lane.queue()
    assert await leader.start(lane.sessions, reconcile_stale=True)
    if end == "busy":
        await asyncio.wait_for(lane.entered.wait(), 30)
    assert not await lane.router.start(lane.sessions, reconcile_stale=True)
    if end == "shutdown":
        await leader.stop()
    else:
        async with pool.connect() as other:
            pid = await other.scalar(
                text("""
                    SELECT pid FROM pg_locks WHERE locktype = 'advisory' AND granted
                    AND database = (SELECT oid FROM pg_database WHERE datname = current_database())
                    AND classid::bigint = :high AND objid::bigint = :low AND objsubid = 1
                """),
                {
                    "high": leadership._SKILL_EVALUATION_WORKER_LOCK_ID >> 32,
                    "low": leadership._SKILL_EVALUATION_WORKER_LOCK_ID & 0xFFFFFFFF,
                },
            )
            assert pid
            assert await other.scalar(text("select pg_terminate_backend(:pid,5000)"), {"pid": pid})
    async with asyncio.timeout(30):
        while lane.router.standby:
            assert lane.router._task and not lane.router._task.done()
            await asyncio.sleep(0.05)
    if end == "busy":
        assert await lane.poll(active) == "grading"
        assert len(lane.calls) == 1
        lane.release.set()
        await wait_for_state(lane, active, "completed")
    job = await lane.queue("takeover")
    await wait_for_state(lane, job, "completed")
    if end != "shutdown":
        assert leader.standby
    if end == "busy":
        await lane.check(4, 2)
    else:
        await lane.check(2, 1)


@pytest.mark.parametrize("workers", [1, 2, 3], indirect=True)
async def test_bounded_pool_leaves_room_for_api(lane, workers):
    leader, pool = workers
    await set_slot_limit(pool, pool.pool.size() + 3)
    left = await lane.queue()
    right = await lane.queue("second")
    lane.release.clear()
    assert await leader.start(lane.sessions, reconcile_stale=True)
    async with asyncio.timeout(30):
        while len(lane.calls) < 2:
            assert leader._task and not leader._task.done()
            await asyncio.sleep(0.05)
    async with pool.connect() as observer, asyncio.timeout(30):
        while True:
            snapshot = (
                await observer.execute(
                    text("""
            SELECT count(*), count(l.pid), count(l.pid) FILTER (WHERE a.xact_start IS NOT NULL)
              FROM pg_stat_activity a LEFT JOIN pg_locks l
                ON l.pid = a.pid AND l.locktype = 'advisory' AND l.granted
             WHERE a.datname = current_database() AND a.usename = current_user
        """)
                )
            ).one()
            assert 4 <= snapshot[0] <= pool.pool.size() + 3
            if snapshot[1:] == (3, 0):
                break
            await observer.rollback()
            await asyncio.sleep(0.05)
    assert await lane.poll(left) == "grading"
    await lane.cancel(left)
    assert await lane.poll(right) == "grading"
    lane.release.set()
    await wait_for_state(lane, right, "completed")
    await leader.stop()
    assert await lane.poll(left) == "cancelled"
    assert pool.pool.checkedout() == 0
    await lane.check(3, 3)
    async with pool.connect() as observer:
        assert (
            await observer.scalar(
                text("""
            SELECT count(*) FROM pg_locks WHERE locktype = 'advisory' AND granted
              AND database = (SELECT oid FROM pg_database WHERE datname = current_database())
        """)
            )
            == 0
        )


async def leader_count(observer: AsyncEngine) -> int:
    key = leadership._SKILL_EVALUATION_WORKER_LOCK_ID
    async with observer.connect() as connection:
        return int(
            await connection.scalar(
                text("""
            SELECT count(*) FROM pg_locks WHERE locktype='advisory' AND granted
            AND database=(SELECT oid FROM pg_database WHERE datname=current_database())
            AND classid::bigint=:high AND objid::bigint=:low AND objsubid=1
        """),
                {"high": key >> 32, "low": key & 0xFFFFFFFF},
            )
        )


async def verify_handoff(
    lane: Lane,
    job: tuple[str, UUID],
    leader: SkillEvaluationWorker,
    pool: AsyncEngine,
    timing: RecoveryTiming,
) -> None:
    observer = create_async_engine(pool.url, pool_size=1, max_overflow=0)
    sessions = async_sessionmaker(observer)
    try:
        async with asyncio.timeout(30):
            while True:
                if lane.entered.is_set() and not lane.release.is_set():
                    timing.mark("sent")
                    assert not leader.standby and leader._holds_leader_lock
                    assert await leader_count(observer) == 1
                    timing.mark("leader")
                    lane.release.set()
                try:
                    async with tenant_session(unit_context(TEST_USER_ID), maker=sessions) as db:
                        state = await db.scalar(
                            select(SkillEvaluationRun.status).filter_by(id=job[1])
                        )
                except PoolTimeoutError:
                    timing.mark("query_timeout")
                    raise
                except Exception:
                    timing.mark("query_error")
                    raise
                assert state in {"queued", "running", "grading", "completed"}
                timing.mark(state)
                if state == "completed" and not leader._active_tasks:
                    break
                await asyncio.sleep(0.05)
            assert "leader" in timing.points
            assert await lane.poll(job) == "completed"
            timing.mark("api")
        await leader.stop()
        assert await leader_count(observer) == 0
        assert isinstance(pool.pool, QueuePool)
        assert pool.pool.checkedout() == 0
    finally:
        lane.release.set()
        await observer.dispose()


@pytest.mark.parametrize("workers", [1], indirect=True)
@pytest.mark.parametrize("cancel", [False, True])
async def test_process_death_promotes_standby_and_recovers_once(lane, workers, cancel):
    _, pool = workers
    interrupted = await lane.queue()
    env = dict(
        os.environ,
        DATABASE_URL=pool.url.render_as_string(hide_password=False),
        DB_POOL_SIZE="1",
        DB_MAX_OVERFLOW="0",
        SKILL_INSPECTOR_IMAGE=settings.skill_inspector_image,
        TEST_ROOT=str(settings.data_root),
    )
    child = await asyncio.create_subprocess_exec(
        sys.executable,
        "-m",
        "tests.integration.skill_evaluation_process",
        env=env,
        stdout=asyncio.subprocess.PIPE,
    )
    try:
        assert child.stdout
        assert await asyncio.wait_for(child.stdout.readline(), 90) == b"sent\n"
        lane.calls.append("interrupted")
        assert not await lane.router.start(lane.sessions, reconcile_stale=True)
        assert await lane.poll(interrupted) == "grading"
        if cancel:
            await lane.cancel(interrupted)
        pending = await lane.queue("pending")
        assert await lane.poll(pending) == "queued"
        assert lane.router.standby
        assert await leader_count(pool) == 1
        lane.release.clear()
        with RecoveryTiming() as timing:
            child.kill()
            assert await child.wait() < 0
            timing.mark("exited")
            await verify_handoff(lane, pending, lane.router, pool, timing)
        assert lane.calls.count("interrupted") == 1
        assert await lane.poll(interrupted) == ("cancelled" if cancel else "failed")
        assert await lane.router.reconcile_stale_runs() == 0
        await lane.check(2, 3, 1)
    finally:
        if child.returncode is None:
            child.kill()
            await child.wait()


@pytest.mark.parametrize("workers", [1], indirect=True)
async def test_exhausted_pool_retries_election_when_slot_returns(lane, workers, monkeypatch):
    leader, pool = workers
    job = await lane.queue()
    lane.release.clear()
    with RecoveryTiming() as timing:
        async with pool.connect():
            assert pool.pool.checkedout() == 1
            with monkeypatch.context() as patch:
                patch.setattr(pool.pool, "_timeout", 0.3)
                assert not await leader.start(lane.sessions, reconcile_stale=True)
            assert leader.standby and not lane.calls
        timing.mark("returned")
        await verify_handoff(lane, job, leader, pool, timing)
    await lane.check(2, 1)


async def test_worker_loop_exit_hands_off_before_app_shutdown(lane, workers):
    leader, _ = workers
    assert await leader.start(lane.sessions, reconcile_stale=True)
    assert not await lane.router.start(lane.sessions, reconcile_stale=True)
    await wait_for_state(lane, await lane.queue(), "completed")
    assert leader._task
    leader._task.cancel()
    try:
        with pytest.raises(asyncio.CancelledError):
            await leader._task
        assert not leader._holds_leader_lock
        await wait_for_state(lane, await lane.queue("after exit"), "completed")
        await lane.check(4, 2)
    finally:
        with pytest.raises(asyncio.CancelledError):
            await leader.stop()


@pytest.mark.parametrize("workers", [1], indirect=True)
async def test_waiting_api_can_cancel_before_worker_rechecks_consent(lane, workers, monkeypatch):
    job = await lane.queue()
    mark = runtime.mark_grading
    pending = []

    async def grading(db, run):
        await mark(db, run)
        waiting = asyncio.Event()

        async def cancel():
            waiting.set()
            await lane.cancel(job)

        pending.append(asyncio.create_task(cancel()))
        await waiting.wait()
        assert not pending[0].done()

    monkeypatch.setattr(runtime, "mark_grading", grading)
    try:
        await lane.run(job)
    finally:
        await asyncio.gather(*pending)
    assert await lane.poll(job) == "cancelled"
    await lane.check(0, 0)


@pytest.mark.parametrize("workers", [1], indirect=True)
@pytest.mark.parametrize("cancel", [False, True], ids=["resume", "cancel"])
async def test_grading_refresh_after_pool_contention(
    lane: Lane,
    workers: tuple[SkillEvaluationWorker, AsyncEngine],
    monkeypatch: pytest.MonkeyPatch,
    cancel: bool,
) -> None:
    worker, pool = workers
    job = await lane.queue()
    timed_out = False
    async with tenant_session(unit_context(TEST_USER_ID), maker=lane.sessions) as db:
        refresh = db.refresh

        async def busy_once(run: SkillEvaluationRun) -> None:
            nonlocal timed_out
            monkeypatch.setattr(db, "refresh", refresh)
            assert run.status == "grading" and not db.in_transaction()
            try:
                async with pool.connect():
                    with monkeypatch.context() as patch:
                        patch.setattr(pool.pool, "_timeout", 0.3)
                        await refresh(run)
            except PoolTimeoutError:
                timed_out = True
                if cancel:
                    await lane.cancel(job)
                raise

        monkeypatch.setattr(db, "refresh", busy_once)
        await worker.run_once(db, job[1])
        await db.commit()

    assert timed_out
    assert await lane.poll(job) == ("cancelled" if cancel else "completed")
    if cancel:
        await lane.check(0, 0)
    else:
        await lane.check(2, 1)
    assert isinstance(pool.pool, QueuePool) and pool.pool.checkedout() == 0


@pytest.mark.parametrize("workers", [1], indirect=True)
async def test_recovery_revisits_job_that_was_live_at_election(lane, workers, monkeypatch):
    leader, _ = workers
    job = await lane.queue()
    monkeypatch.setattr(runtime, "_RECOVERY_SECONDS", 1)
    lane.release.clear()

    class Crash(BaseException):
        pass

    async def crash_after_election(messages):
        lane.calls.append("lost")
        lane.entered.set()
        await lane.release.wait()
        raise Crash()

    lane.ainvoke = crash_after_election
    active = asyncio.create_task(lane.run(job))
    try:
        await asyncio.wait_for(lane.entered.wait(), 30)
        assert await leader.start(lane.sessions, reconcile_stale=True)
        assert await lane.poll(job) == "grading"
    finally:
        lane.release.set()
        with pytest.raises(Crash):
            await active
    await wait_for_state(lane, job, "failed")
    assert await leader.reconcile_stale_runs() == 0
    await lane.check(0, 2, 1)


async def set_slot_limit(pool, total):
    role = pool.url.username
    assert re.fullmatch(r"moldy_i06_app_[a-f0-9]{12}", role)
    async with TestSession() as owner:
        await owner.execute(text(f'ALTER ROLE "{role}" CONNECTION LIMIT {int(total)}'))
        await owner.commit()


@pytest.mark.parametrize("workers", [1], indirect=True)
@pytest.mark.parametrize("available", [1, 2])
async def test_server_slot_shortage_defers_work_without_losing_the_queue(
    lane, workers, available, caplog, monkeypatch
):
    leader, pool = workers
    job = await lane.queue()
    attempted = asyncio.Event()
    run_once = SkillEvaluationWorker.run_once

    async def observe(*args):
        result = await run_once(*args)
        attempted.set()
        return result

    monkeypatch.setattr(SkillEvaluationWorker, "run_once", observe)
    await set_slot_limit(pool, available)
    try:
        started = await leader.start(lane.sessions, reconcile_stale=True)
        assert started == (available == 2)
        if started:
            await asyncio.wait_for(attempted.wait(), 30)
        assert not lane.calls
        assert await lane.poll(job) == "queued"
        assert "Evaluation worker failed" not in caplog.text
        lane.release.clear()
    finally:
        await set_slot_limit(pool, 3)
    async with asyncio.timeout(30):
        try:
            await lane.entered.wait()
            assert await lane.poll(job) == "grading"
            assert len(leader._active_tasks) == 1
        finally:
            lane.release.set()
        await asyncio.gather(*leader._active_tasks)
        assert await lane.poll(job) == "completed"
    assert "Evaluation worker failed" not in caplog.text
    await lane.check(2, 1)
