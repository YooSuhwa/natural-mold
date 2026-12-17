"""Leader handoff and pool starvation under the application role on PostgreSQL."""

import asyncio
import os
import re
import sys

import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine

from app.config import settings
from app.services import skill_evaluation_worker as runtime
from app.services import skill_evaluation_worker_leader as leadership
from app.services.skill_evaluation_worker import SkillEvaluationWorker
from tests.conftest import TestSession
from tests.integration.test_skill_evaluation_workers_pg import lane as lane


@pytest.fixture
async def workers(lane, monkeypatch, request):
    size = getattr(request, "param", 5)
    # Close the RLS fixture's setup pool before measuring application sessions.
    await lane.sessions.kw["bind"].dispose()
    pool = create_async_engine(
        lane.sessions.kw["bind"].url, pool_size=size, max_overflow=0, pool_timeout=0.6
    )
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
    async with asyncio.timeout(8):
        while True:
            status = await lane.poll(job)
            if status == expected:
                return
            assert status in {"queued", "running", "grading"}
            await asyncio.sleep(0.05)


@pytest.mark.parametrize("end", ["shutdown", "disconnect", "busy"])
async def test_standby_takes_over_without_restart(lane, workers, end):
    leader, pool = workers
    if end == "busy":
        leader.max_concurrent = 1
        lane.release.clear()
        active = await lane.queue()
    assert await leader.start(lane.sessions, reconcile_stale=True)
    if end == "busy":
        await asyncio.wait_for(lane.entered.wait(), 6)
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
    async with asyncio.timeout(7):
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
    # Enforce the complete server-side budget, including sessions outside the pool.
    await set_slot_limit(pool, pool.pool.size() + 3)
    left = await lane.queue()
    right = await lane.queue("second")
    lane.release.clear()
    assert await leader.start(lane.sessions, reconcile_stale=True)
    async with asyncio.timeout(6):
        while len(lane.calls) < 2:
            assert leader._task and not leader._task.done()
            await asyncio.sleep(0.05)
    async with pool.connect() as observer:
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
        assert snapshot[1:] == (3, 0)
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
        DB_POOL_TIMEOUT="1",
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
        assert await asyncio.wait_for(child.stdout.readline(), 40) == b"sent\n"
        lane.calls.append("interrupted")
        assert not await lane.router.start(lane.sessions, reconcile_stale=True)
        assert await lane.poll(interrupted) == "grading"
        if cancel:
            await lane.cancel(interrupted)
        pending = await lane.queue("pending")
        assert await lane.poll(pending) == "queued"
        child.kill()
        assert await child.wait() < 0
        await wait_for_state(lane, pending, "completed")
        assert not lane.router.standby
        assert await lane.poll(interrupted) == ("cancelled" if cancel else "failed")
        assert await lane.router.reconcile_stale_runs() == 0
        await lane.check(2, 3, 1)
    finally:
        if child.returncode is None:
            child.kill()
            await child.wait()


@pytest.mark.parametrize("workers", [1], indirect=True)
async def test_exhausted_pool_retries_election_when_slot_returns(lane, workers):
    leader, pool = workers
    job = await lane.queue()
    async with pool.connect():
        assert not await leader.start(lane.sessions, reconcile_stale=True)
        assert leader.standby and not lane.calls
    await wait_for_state(lane, job, "completed")
    assert not leader.standby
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
        await asyncio.wait_for(lane.entered.wait(), 6)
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
            await asyncio.wait_for(attempted.wait(), 5)
        assert not lane.calls
        assert await lane.poll(job) == "queued"
        assert "Evaluation worker failed" not in caplog.text
    finally:
        await set_slot_limit(pool, 3)
    await wait_for_state(lane, job, "completed")
    await lane.check(2, 1)
