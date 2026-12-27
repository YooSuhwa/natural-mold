import asyncio
from contextlib import suppress
from uuid import UUID, uuid4

import pytest
from sqlalchemy import select, text

from app.database import session_org, tenant_session
from app.models.skill_builder_session import utc_now_naive
from app.models.skill_evaluation import SkillEvaluationRun as Run
from app.services import skill_evaluation_worker as runtime
from app.services import skill_evaluation_worker_leader as leadership
from app.services.skill_evaluation_queue import SkillEvaluationQueueFull
from app.services.skill_evaluation_worker import SkillEvaluationWorker
from app.services.skill_evaluation_worker_state import mark_grading
from tests.authz.unit_scope_fixture import TEST_ORG_ID, TEST_TENANT_ID, unit_context
from tests.conftest import TEST_USER_ID, TestSession
from tests.integration.test_skill_evaluation_workers_pg import lane as lane
from tests.skill_intake import test_agent_materials as materials
from tests.test_skill_evaluation_dispatch import never_execute, persist_agent, stub_agent


class ObservedWorker(SkillEvaluationWorker):
    def __init__(self, **kwargs):
        super().__init__(**kwargs)
        self.scanned = asyncio.Event()
        self.resume_scan = asyncio.Event()
        self.resume_scan.set()
        self.demoted = asyncio.Event()
        self.started: asyncio.Queue[str] = asyncio.Queue()
        self.done: asyncio.Queue[UUID] = asyncio.Queue()

    async def _refresh(self, *, periodic):
        await super()._refresh(periodic=periodic)
        self.scanned.set()
        await self.resume_scan.wait()

    async def _campaign(self, stopping):
        self.demoted.set()
        await stopping.wait()

    async def _execute_run_with_session(self, item):
        self.started.put_nowait(item.kind)
        await super()._execute_run_with_session(item)

    def _finished(self, item, task):
        super()._finished(item, task)
        self.done.put_nowait(item.run_id)

    def add(self, run_id, kind):
        self.enqueue(run_id, kind=kind, tenant_id=TEST_TENANT_ID, user_id=TEST_USER_ID)


class AgentRunner:
    def __init__(self, installed):
        self.installed = installed
        self.entered: asyncio.Queue[UUID] = asyncio.Queue()
        self.release = asyncio.Event()

    async def queue(self):
        async with TestSession() as db:
            return (await persist_agent(db, *self.installed)).id

    async def execute(self, db, context, run):
        assert not db.in_transaction()
        assert run.status == "running" and run.started_at is not None
        assert session_org(db) == TEST_ORG_ID
        assert run.run_config == context.config
        assert await db.scalar(text("SELECT current_setting('app.org_id')")) == str(TEST_ORG_ID)
        await db.commit()
        await self.entered.put(run.id)
        await self.release.wait()
        await mark_grading(db, run)
        await db.commit()
        run.status = "completed"
        run.completed_at = utc_now_naive()
        await db.commit()
        return run


@pytest.fixture
async def agents(lane, tmp_path, monkeypatch):
    monkeypatch.setattr(materials, "KEY", {"Idempotency-Key": "queue-package"})
    async with TestSession() as db:
        runner = AgentRunner(
            await materials.install(db, lane.client, monkeypatch, tmp_path, materials.BUNDLE)
        )
    monkeypatch.setattr(runtime, "async_session", lane.sessions)
    monkeypatch.setattr(leadership, "engine", lane.sessions.kw["bind"])
    monkeypatch.setattr(leadership, "_leader_connection", None)
    monkeypatch.setattr("app.services.skill_usage_service.async_session", lane.sessions)
    stub_agent(monkeypatch, runner.execute)
    return runner


async def stored(run_id):
    async with TestSession() as db:
        return await db.get_one(Run, run_id)


async def assert_owner_idle(run_id):
    key = leadership._run_key(run_id)
    async with TestSession() as db:
        locks = (
            await db.execute(
                text("""
                SELECT a.pid, a.xact_start FROM pg_locks l
                JOIN pg_stat_activity a ON l.pid = a.pid
                WHERE l.locktype = 'advisory' AND l.granted AND a.datname = current_database()
                  AND l.database = (SELECT oid FROM pg_database WHERE datname = current_database())
                  AND l.objsubid = 1 AND l.classid::bigint = :high AND l.objid::bigint = :low
                """),
                {"high": (key >> 32) & 0xFFFFFFFF, "low": key & 0xFFFFFFFF},
            )
        ).one()
        assert locks.xact_start is None
        assert (
            await db.scalar(select(Run.status).where(Run.id == run_id).with_for_update(nowait=True))
            == "running"
        )
        return locks.pid


@pytest.mark.parametrize("busy", ["answer", "agent"])
async def test_saturated_kind_cannot_block_other_kind(lane, agents, busy, monkeypatch):
    worker = ObservedWorker(queue_max_size=1, max_concurrent=1, agent_max_concurrent=1)
    monkeypatch.setattr(runtime, "_POLL_SECONDS", 60)
    lane.release.clear()
    other = "agent" if busy == "answer" else "answer"

    async def queue(kind, name):
        if kind == "agent":
            return await agents.queue()
        return (await lane.queue(name))[1]

    async def entered(kind, run_id):
        if kind == "agent":
            assert await agents.entered.get() == run_id
        else:
            await lane.entered.wait()
        expected = "running" if kind == "agent" else "grading"
        assert (await stored(run_id)).status == expected

    first = await queue(busy, "first")
    try:
        async with asyncio.timeout(60):
            assert await worker.start(lane.sessions, reconcile_stale=True)
            await entered(busy, first)
            waiting = await queue(busy, "waiting")
            worker.add(waiting, busy)
            with pytest.raises(SkillEvaluationQueueFull):
                worker.reserve_slot(kind=busy)
            parallel = await queue(other, "parallel")
            worker.add(parallel, other)
            await entered(other, parallel)
            assert (await stored(waiting)).status == "queued"
            agent_id = first if busy == "agent" else parallel
            before = await stored(agent_id)
            await assert_owner_idle(agent_id)
            assert await worker.reconcile_stale_runs(lane.sessions) == 0
            assert (await stored(agent_id)).status == "running"
            lane.release.set()
            agents.release.set()
            finished = {await worker.done.get() for _ in (first, waiting, parallel)}
            assert finished == {first, waiting, parallel}
            for job in finished:
                assert (await stored(job)).status == "completed"
            after = await stored(agent_id)
            assert after.run_config == before.run_config
            assert after.started_at == before.started_at
            assert after.runner_model == before.runner_model
            assert after.runner_version == before.runner_version
            assert after.skill_content_hash == before.skill_content_hash
    finally:
        lane.release.set()
        agents.release.set()
        await worker.stop()


@pytest.mark.parametrize("vacancy", ["finish", "discard", "release"])
async def test_agent_queue_vacancy_refills_without_poll(lane, agents, vacancy, monkeypatch):
    worker = ObservedWorker(queue_max_size=1)
    monkeypatch.setattr(runtime, "_POLL_SECONDS", 60)
    if vacancy == "release":
        worker.reserve_slot(kind="agent")
    else:
        occupied = await agents.queue()
        if vacancy == "discard":
            worker.add(occupied, "agent")
            worker.resume_scan.clear()
    next_job = await agents.queue()
    try:
        async with asyncio.timeout(30):
            assert await worker.start(lane.sessions)
            await worker.scanned.wait()
            if vacancy == "finish":
                assert await agents.entered.get() == occupied
                agents.release.set()
            elif vacancy == "release":
                worker.release_slot(kind="agent")
            else:
                async with TestSession() as session:
                    cancelled = await session.get_one(Run, occupied)
                    cancelled.status = "cancelled"
                    cancelled.completed_at = utc_now_naive()
                    await session.commit()
                worker.discard(occupied, kind="agent")
                worker.resume_scan.set()
            assert await agents.entered.get() == next_job
    finally:
        worker.resume_scan.set()
        agents.release.set()
        await worker.stop()
    assert (await stored(next_job)).status == "completed"


async def test_leader_handoff_preserves_owner_until_interruption(lane, agents):
    old = ObservedWorker()
    new = ObservedWorker()
    active = await agents.queue()
    try:
        async with asyncio.timeout(60):
            assert await old.start(lane.sessions, reconcile_stale=True)
            assert await agents.entered.get() == active
            owner = await assert_owner_idle(active)
            await leadership.release_skill_evaluation_worker_leader()
            old.discard(uuid4())
            await old.demoted.wait()
            waiting = await agents.queue()
            assert await new.start(lane.sessions, reconcile_stale=True)
            await new.scanned.wait()
            assert await assert_owner_idle(active) == owner
            ctx = unit_context(TEST_USER_ID)
            async with tenant_session(ctx, maker=lane.sessions) as db:
                assert not await leadership.claim_recovery(db, active)
            assert not new._available("agent")
            assert (await stored(waiting)).status == "queued"
            assert old._task
            old._task.cancel()
            with suppress(asyncio.CancelledError):
                await old.stop()
            async with tenant_session(ctx, maker=lane.sessions) as db:
                assert await leadership.claim_recovery(db, active)
            assert await new.reconcile_stale_runs() == 1
            assert await new.reconcile_stale_runs() == 0
            failed = await stored(active)
            assert failed.status == "failed"
            assert failed.summary and failed.summary["reason_code"] == "evaluation_interrupted"
            assert await agents.entered.get() == waiting
    finally:
        agents.release.set()
        with suppress(asyncio.CancelledError):
            await old.stop()
        await new.stop()
    assert (await stored(waiting)).status == "completed"


async def test_database_refill_excludes_local_duplicates_before_limit(lane, agents):
    worker = ObservedWorker(queue_max_size=2)
    worker._session_factory = lane.sessions
    first = await agents.queue()
    second = await agents.queue()
    answer = await lane.queue()
    worker.add(first, "agent")
    await worker._refill(kind="agent")
    await worker._refill()
    assert (one := worker.pop_next(kind="agent")) is not None and one.run_id == first
    assert (two := worker.pop_next(kind="agent")) is not None and two.run_id == second
    assert (item := worker.pop_next()) is not None and item.run_id == answer[1]


async def test_both_kinds_take_turns_while_slots_remain(lane, agents):
    worker = ObservedWorker(max_concurrent=2, agent_max_concurrent=2)
    lane.release.clear()
    first = await lane.queue("first")
    second = await lane.queue("second")
    left = await agents.queue()
    right = await agents.queue()
    try:
        async with asyncio.timeout(60):
            assert await worker.start(lane.sessions, reconcile_stale=True)
            previous = await worker.started.get()
            for _ in range(3):
                current = await worker.started.get()
                assert current != previous
                previous = current
            assert await agents.entered.get() in (left, right)
            await lane.entered.wait()
    finally:
        lane.release.set()
        agents.release.set()
        await worker.stop(timeout_seconds=60)
    for run_id in (left, right, first[1], second[1]):
        assert (await stored(run_id)).status == "completed"


async def test_leader_cleans_orphans_on_start_and_periodic_recovery(
    lane, agents, monkeypatch, tmp_path
):
    from app.config import settings
    from app.models.skill_evaluation import SkillEvaluationTrial as Trial
    from app.skills.intake import agent_resources
    from app.skills.intake.agent_workspace import TrialWorkspace
    from app.skills.intake.evaluation_trials import add_trial, cleanup_query

    ctx = unit_context(TEST_USER_ID)
    worker = ObservedWorker()
    worker.resume_scan.clear()
    monkeypatch.setattr(settings, "data_root", str(tmp_path))
    monkeypatch.setattr(runtime, "_RECOVERY_SECONDS", 0)
    monkeypatch.setattr(runtime, "_POLL_SECONDS", 0)
    boxes = {}

    async def cleanup(run_id, trial_id, resource_key, sandbox_id, *, require_match):
        assert not require_match
        assert boxes.pop(run_id) == (trial_id, resource_key, sandbox_id)
        async with tenant_session(ctx, maker=lane.sessions) as rival:
            assert not await leadership.claim_recovery(rival, run_id)
        return True

    async def create():
        job = await agents.queue()
        async with tenant_session(ctx, maker=lane.sessions) as db:
            run = await db.get_one(Run, job)
            run.status, run.started_at = "running", utc_now_naive()
            await db.commit()
            trial = await add_trial(db, ctx, job, case_index=0, repeat_index=0, arm="with_skill")
            assert trial is not None
            await db.commit()
            assert await agent_resources.reserve_workspace(db, ctx, job, trial.id)
            TrialWorkspace.open(
                run_id=job, trial_id=trial.id, slug="demo", scripts=(), skill=(), inputs=()
            )
            hooks = agent_resources.sandbox_hooks(db, ctx, job, trial.id, never_execute)
            key = uuid4()
            box = f"sandbox-{key}"
            assert await hooks.reserve(key)
            assert await hooks.bind(key, box)
            boxes[job] = (trial.id, key, box)
            return job, trial.id

    async def check(job, trial_id, *, live):
        workspace = tmp_path / "skill-evaluation-runs" / str(job) / str(trial_id)
        assert workspace.exists() is live
        assert (job in boxes) is live
        async with tenant_session(ctx, maker=lane.sessions) as db:
            run = await db.get_one(Run, job)
            trial = await db.get_one(Trial, trial_id)
            assert run.cleanup_pending is live
            assert run.status == ("running" if live else "failed")
            assert trial.status == ("running" if live else "unmeasured")
            assert trial.reason_code == (None if live else "evaluation_interrupted")
            assert bool(await db.scalar(cleanup_query(ctx, job))) is live

    monkeypatch.setattr(agent_resources, "cleanup_evaluation_sandbox", cleanup)
    abandoned = await create()
    active = await create()
    try:
        async with asyncio.timeout(60):
            async with (
                tenant_session(ctx, maker=lane.sessions) as db,
                leadership.own_evaluation(db, active[0]) as owns,
            ):
                assert owns
                assert await worker.start(lane.sessions, reconcile_stale=True)
                assert abandoned[0] not in boxes and active[0] in boxes
                await worker.scanned.wait()
                await check(*abandoned, live=False)
                await check(*active, live=True)
            worker.scanned.clear()
            worker.resume_scan.set()
            await worker.scanned.wait()
            await check(*active, live=False)
    finally:
        worker.resume_scan.set()
        await worker.stop()
