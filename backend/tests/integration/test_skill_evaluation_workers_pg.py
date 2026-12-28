"""Concurrent evaluation claims, API polling and restart recovery on PostgreSQL 16."""

import asyncio
import json
from datetime import UTC, datetime
from types import SimpleNamespace
from uuid import UUID, uuid5

import pytest
from sqlalchemy import delete, select, text
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.config import settings
from app.database import tenant_session
from app.dependencies import get_db
from app.hooks.base import ModelCharge
from app.llm_gateway import reserved, transports
from app.models.execution_contract import Attempt, ChargeLink, Reservation
from app.models.spend_event import SpendEvent
from app.models.system_llm_setting import SystemLlmSetting
from app.services import skill_evaluation_worker as runtime
from app.services.execution_contract.settlement import Evidence, Line, reconcile
from app.services.skill_evaluation_worker import SkillEvaluationWorker
from app.services.skill_evaluation_worker_tenants import company_session
from app.services.skill_evaluation_worker_types import SkillEvaluationExecutionError
from app.skills.intake.evaluation import CRITERIA
from tests.authz.i06_rls_lab import async_url, rls_lab
from tests.authz.unit_scope_fixture import TEST_TENANT_ID, unit_context
from tests.conftest import TEST_USER_ID, TestSession
from tests.skill_intake.send_paths import answering
from tests.skill_intake.test_evaluation import _install_for_evaluation


class Lane:
    def __init__(self, client, skill, sessions):
        self.client = client
        self.sessions = sessions
        self.root = f"/api/skills/{skill.id}/evaluations"
        self.calls = []
        self.entered = asyncio.Event()
        self.release = asyncio.Event()
        self.router = SkillEvaluationWorker()
        self.release.set()

    async def quote(self, name="first"):
        created = await self.client.post(
            self.root, json={"name": name, "evals": [{"input": name, "expected": "one"}]}
        )
        assert created.status_code == 201, created.text
        path = self.root + "/" + created.json()["id"]
        options = {"version": 2, "trigger_enabled": False, "baseline_comparison": False}
        estimate = await self.client.post(path + "/estimate", json=options)
        assert estimate.status_code == 200, estimate.text
        quote = estimate.json()
        assert (quote["model_call_count"], quote["max_model_calls"]) == (2, 3)
        body = dict(
            options,
            quote_id=quote["quote_id"],
            expires_at=quote["expires_at"],
            budget_usd=quote["maximum_usd"],
            paid_consent=True,
            external_consent=True,
        )
        return path + "/runs", body

    async def queue(self, name="first", copies=1):
        return await self.submit(*await self.quote(name), copies=copies)

    async def submit(self, runs, body, copies=1):
        results = await asyncio.gather(*(self.client.post(runs, json=body) for _ in range(copies)))
        for response in results:
            assert response.status_code == 201, response.text
        ids = {UUID(r.json()["id"]) for r in results}
        assert len(ids) == 1
        return runs, ids.pop()

    async def run(self, job):
        async with company_session(TEST_TENANT_ID, TEST_USER_ID, maker=self.sessions) as db:
            try:
                await SkillEvaluationWorker().run_once(db, job[1])
                await db.commit()
            except SkillEvaluationExecutionError as exc:
                if "run is not queued" not in str(exc):
                    raise

    async def poll(self, job):
        result = await self.client.get(job[0])
        assert result.status_code == 200, result.text
        rows = result.json()
        assert [row["id"] for row in rows] == [str(job[1])]
        return rows[0]["status"]

    async def cancel(self, job):
        result = await self.client.post(f"{job[0]}/{job[1]}/cancel", json={"reason": "user"})
        assert result.status_code == 200, result.text
        assert result.json()["status"] == "cancelled"

    async def ainvoke(self, messages):
        self.calls.append(messages[0][1].split()[0])
        self.entered.set()
        await asyncio.wait_for(self.release.wait(), 60)
        content = (
            "one"
            if messages[0][1].startswith("Answer")
            else json.dumps({"criteria": dict.fromkeys(CRITERIA, True), "goal_met": 1})
        )
        return SimpleNamespace(
            content=content, usage_metadata={"input_tokens": 50, "output_tokens": 10}
        )

    async def check(self, settled, released, unknown=0):
        async with TestSession() as db:
            attempts = set(await db.scalars(select(Attempt.attempt_id)))
            charges = list(await db.scalars(select(ChargeLink.attempt_id)))
            posted = set(await db.scalars(select(ChargeLink.spend_event_id)))
            assert len(posted) == settled
            assert posted == set(await db.scalars(select(SpendEvent.event_id)))
            states = list(await db.scalars(select(Reservation.state)))
            assert len(self.calls) == len(attempts) == settled + unknown
            assert len(charges) == len(set(charges)) == settled and set(charges) <= attempts
            assert sorted(states) == sorted(
                ["settled"] * settled + ["released"] * released + ["unknown"] * unknown
            )


@pytest.fixture
async def lane(client, test_app, tmp_path, monkeypatch):
    with rls_lab() as lab:
        owner = create_async_engine(async_url(lab.admin_url))
        app = create_async_engine(async_url(lab.app_url))
        try:
            monkeypatch.setitem(TestSession.kw, "bind", owner)
            async with TestSession() as db:
                await db.execute(
                    delete(SystemLlmSetting).filter_by(
                        role="text_primary", tenant_id=None, credential_id=None
                    )
                )
                skill = await _install_for_evaluation(db, client, tmp_path, monkeypatch)
                await db.commit()
            monkeypatch.setattr(settings, "db_rls_enabled", True)
            service = Lane(client, skill, async_sessionmaker(app, expire_on_commit=False))
            async with app.connect() as connection:
                assert await connection.scalar(
                    text(
                        "SELECT NOT rolsuper AND NOT rolbypassrls "
                        "FROM pg_roles WHERE rolname=current_user"
                    )
                )

            async def scoped_request():
                async with tenant_session(unit_context(TEST_USER_ID), maker=service.sessions) as db:
                    yield db

            monkeypatch.setitem(test_app.dependency_overrides, get_db, scoped_request)
            monkeypatch.setattr(
                reserved, "tenant_session", lambda ctx: tenant_session(ctx, maker=service.sessions)
            )
            monkeypatch.setattr(
                "app.routers.skill_evaluations.skill_evaluation_worker", service.router
            )
            model = answering(lambda messages: service.ainvoke(messages))
            monkeypatch.setattr(transports, "chat_model", model)
            yield service
        finally:
            await app.dispose()
            await owner.dispose()


async def test_duplicate_submission_and_two_workers(lane, monkeypatch):
    job = await lane.queue(copies=3)
    first = asyncio.Event()
    resume = asyncio.Event()
    build = runtime.build_context

    async def pause_first(*args):
        context = await build(*args)
        if not first.is_set():
            first.set()
            await asyncio.wait_for(resume.wait(), 60)
        return context

    monkeypatch.setattr(runtime, "build_context", pause_first)
    task = asyncio.create_task(lane.run(job))
    try:
        await asyncio.wait_for(first.wait(), 30)
        await asyncio.wait_for(lane.run(job), 30)
    finally:
        resume.set()
        await task
    assert await lane.poll(job) == "completed"
    await lane.check(2, 1)


async def test_parallel_runs_cancel_only_one_and_poll(lane):
    left = await lane.queue()
    right = await lane.queue("second")
    lane.release.clear()
    tasks = [asyncio.create_task(lane.run(job)) for job in (left, right)]
    try:
        async with asyncio.timeout(10):
            while len(lane.calls) < 2:
                if any(t.done() for t in tasks):
                    for t in tasks:
                        if t.done():
                            t.result()
                    pytest.fail("worker stopped before reaching the model")
                await asyncio.sleep(0.01)
        assert await asyncio.gather(lane.poll(left), lane.poll(right)) == ["grading", "grading"]
        await lane.cancel(left)
        assert await asyncio.gather(lane.poll(left), lane.poll(right)) == ["cancelled", "grading"]
    finally:
        lane.release.set()
        await asyncio.gather(*tasks)
    assert await asyncio.gather(lane.poll(left), lane.poll(right)) == ["cancelled", "completed"]
    await lane.check(3, 3)


async def test_live_worker_survives_recovery(lane):
    job = await lane.queue()
    lane.release.clear()
    task = asyncio.create_task(lane.run(job))
    try:
        await asyncio.wait_for(lane.entered.wait(), 30)
        assert await SkillEvaluationWorker().reconcile_stale_runs(lane.sessions) == 0
        assert await lane.poll(job) == "grading"
    finally:
        lane.release.set()
        await task
    assert await lane.poll(job) == "completed"
    await lane.check(2, 1)


@pytest.mark.parametrize("cancel", [True, False])
async def test_crash_and_two_recoveries(lane, cancel):
    job = await lane.queue()

    class Crash(BaseException):
        pass

    async def crash(messages):
        lane.calls.append("lost")
        if cancel:
            await lane.cancel(job)
        raise Crash()

    lane.ainvoke = crash
    with pytest.raises(Crash):
        await lane.run(job)
    counts = await asyncio.gather(
        *(SkillEvaluationWorker().reconcile_stale_runs(lane.sessions) for _ in range(2))
    )
    assert sorted(counts) == [0, 1]
    assert await SkillEvaluationWorker().reconcile_stale_runs(lane.sessions) == 0
    await lane.run(job)
    assert await lane.poll(job) == ("cancelled" if cancel else "failed")
    await lane.check(0, 2, 1)

    async with TestSession() as db:
        attempt = (await db.scalars(select(Attempt.attempt_id))).one()
    charge = ModelCharge(uuid5(attempt, "model"), 50, 10, 0.00007, None, datetime.now(UTC).date())

    async def receipt():
        async with tenant_session(unit_context(TEST_USER_ID), maker=lane.sessions) as db:
            await reconcile(db, attempt, Evidence("charged", "late"), (Line.measured(charge),))
            await db.commit()

    await asyncio.gather(receipt(), receipt())
    await lane.check(1, 2)
    assert await lane.poll(job) == ("cancelled" if cancel else "failed")


async def test_cancel_during_preparation_is_terminal(lane, monkeypatch):
    job = await lane.queue()
    build = runtime.build_context

    async def cancel_before_start(*args):
        context = await build(*args)
        await lane.cancel(job)
        return context

    monkeypatch.setattr(runtime, "build_context", cancel_before_start)
    await asyncio.wait_for(lane.run(job), 10)
    assert await lane.poll(job) == "cancelled"
    await lane.check(0, 0)


async def test_leader_picks_up_committed_jobs_after_restart_and_from_peer(lane, monkeypatch):
    from app.services import skill_evaluation_worker_leader as leadership

    first = await lane.queue()
    assert lane.router.pop_next() is not None
    leader = SkillEvaluationWorker()
    monkeypatch.setattr(runtime, "async_session", lane.sessions)
    monkeypatch.setattr(leadership, "engine", lane.sessions.kw["bind"])
    monkeypatch.setattr("app.services.skill_usage_service.async_session", lane.sessions)
    monkeypatch.setattr(leadership, "_leader_connection", None)

    async def wait_completed(job):
        async with asyncio.timeout(30):
            while True:
                state = await lane.poll(job)
                if state not in ("queued", "grading", "running"):
                    assert state == "completed"
                    return
                await asyncio.sleep(0.1)

    try:
        assert await leader.start(lane.sessions, reconcile_stale=True)
        await wait_completed(first)
        assert not await lane.router.start(lane.sessions, reconcile_stale=True)
        next_job = await lane.queue("from peer")
        await wait_completed(next_job)
        assert lane.router.pop_next() is None
        await lane.check(4, 2)
    finally:
        await lane.router.stop()
        await leader.stop()


async def test_cancel_wins_before_timeout_is_persisted(lane, monkeypatch):
    from app.services import skill_evaluation_worker_outcomes as outcomes

    job = await lane.queue()
    record = outcomes.mark_execution_error_failed

    async def timeout(messages):
        lane.calls.append("lost")
        raise TimeoutError

    async def cancel_before_failure(*args):
        await lane.cancel(job)
        await record(*args)

    lane.ainvoke = timeout
    monkeypatch.setattr(outcomes, "mark_execution_error_failed", cancel_before_failure)
    await asyncio.wait_for(lane.run(job), 10)
    assert await lane.poll(job) == "cancelled"
    await lane.check(0, 2, 1)
