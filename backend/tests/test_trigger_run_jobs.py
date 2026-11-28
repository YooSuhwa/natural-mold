"""A trigger firing handed to the run workers: recorded by the scheduler, executed once."""

from __future__ import annotations

import asyncio
import uuid
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from unittest.mock import patch

import pytest
from httpx import AsyncClient
from sqlalchemy import select

from app.config import settings
from app.conversation_runs import site, triggers
from app.conversation_runs.site import RUN_JOB, TRIGGER_JOB
from app.jobs import registry, service
from app.jobs.worker import Worker
from app.models.agent_trigger_run import AgentTriggerRun
from app.models.job import Job
from tests.conftest import TestSession
from tests.job_wait_helpers import waiting_for_job
from tests.test_trigger_executor import _seed_full_setup

INVOKE = "app.agent_runtime.trigger_executor.execute_agent_invoke"
EXECUTOR_SESSION = "app.agent_runtime.trigger_executor.async_session"


@pytest.fixture(autouse=True)
def _isolated() -> Iterator[None]:
    saved = dict(registry._TYPES)  # noqa: SLF001
    site.forget_workers()
    yield
    site.forget_workers()
    registry._TYPES.clear()  # noqa: SLF001
    registry._TYPES.update(saved)  # noqa: SLF001


def _worker(name: str = "runs-1", types: tuple[str, ...] = (TRIGGER_JOB,)) -> Worker:
    return Worker(worker_id=name, concurrency=2, maker=TestSession, types=types)


async def _alive(worker: Worker) -> None:
    await worker._beat_worker()  # noqa: SLF001 - what the worker loop does every poll
    site.forget_workers()


async def _jobs() -> list[Job]:
    async with TestSession() as db:
        return list(await db.scalars(select(Job).where(Job.type == TRIGGER_JOB)))


async def _runs(trigger_id: uuid.UUID) -> list[AgentTriggerRun]:
    async with TestSession() as db:
        return list(
            await db.scalars(
                select(AgentTriggerRun).where(AgentTriggerRun.trigger_id == trigger_id)
            )
        )


async def _drain(worker: Worker) -> None:
    assert await worker.run_once() == 1
    await worker.drain()


async def test_a_firing_runs_here_until_the_operator_switches() -> None:
    trigger_id, _ = await _seed_full_setup()
    await _alive(_worker())

    assert await triggers.hand_firing_to_workers(trigger_id) is None
    assert await _jobs() == []


async def test_a_firing_needs_a_worker_that_takes_trigger_jobs(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(settings, "chat_run_execution", "worker")
    trigger_id, _ = await _seed_full_setup()
    # A worker that only takes chat runs does not make the scheduler hand over a firing.
    await _alive(_worker("chat-only", (RUN_JOB,)))

    assert await triggers.hand_firing_to_workers(trigger_id) is None
    assert await _jobs() == []


async def test_the_default_worker_never_takes_agent_run_jobs() -> None:
    assert not set(site.RUN_JOBS) & set(Worker(worker_id="other", maker=TestSession).types)


async def test_the_scheduler_records_the_firing_and_a_worker_executes_it(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(settings, "chat_run_execution", "worker")
    trigger_id, _ = await _seed_full_setup()
    worker = _worker()
    await _alive(worker)

    with (
        patch(INVOKE, return_value="뉴스 결과입니다") as invoke,
        patch(EXECUTOR_SESSION, TestSession),
    ):
        from app.scheduler import execute_scheduled_trigger

        with patch("app.scheduler.scheduler_leader_is_healthy", return_value=True):
            await execute_scheduled_trigger(str(trigger_id), "fingerprint")
        # Nothing ran in the scheduler's process: the job holds references only.
        assert invoke.call_count == 0
        [job] = await _jobs()
        assert job.state == "queued"
        assert set(job.payload) == {"trigger_id", "force", "fired_at"}
        assert job.payload["trigger_id"] == str(trigger_id)

        await _drain(worker)
        assert invoke.call_count == 1

    [job] = await _jobs()
    [run] = await _runs(trigger_id)
    assert job.state == "succeeded"
    assert job.result == {"trigger_run_id": str(run.id), "status": "success"}
    assert (run.status, run.source) == ("success", "scheduled")


async def test_a_firing_is_not_started_again_after_its_worker_died(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The model was called and the answer delivered, then the worker died before it
    could finish the job. The next worker reports that run; it calls nothing again."""
    monkeypatch.setattr(settings, "chat_run_execution", "worker")
    trigger_id, _ = await _seed_full_setup()
    first, second = _worker("runs-1"), _worker("runs-2")
    await _alive(first)

    with patch(INVOKE, return_value="보냈습니다") as invoke, patch(EXECUTOR_SESSION, TestSession):
        assert await triggers.hand_firing_to_workers(trigger_id) is not None
        lease = {TRIGGER_JOB: settings.chat_run_job_lease_seconds}
        async with TestSession() as db:
            claim = await service.claim(
                db, worker_id=first.worker_id, types=(TRIGGER_JOB,), lease=lease
            )
        assert claim is not None
        # The first worker executes the firing and dies holding the job.
        from app.agent_runtime.trigger_executor import execute_trigger

        await execute_trigger(str(trigger_id))
        assert invoke.call_count == 1
        async with TestSession() as db:
            job = await db.get(Job, claim.job_id)
            assert job is not None
            job.lease_until = service.now() - timedelta(seconds=1)
            await db.commit()

        await _drain(second)
        assert invoke.call_count == 1

    [job] = await _jobs()
    [run] = await _runs(trigger_id)
    assert (job.state, job.attempts) == ("succeeded", 2)
    assert job.result == {"trigger_run_id": str(run.id), "status": "success", "repeated": True}


async def test_a_worker_that_died_before_accepting_leaves_the_firing_to_the_next(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(settings, "chat_run_execution", "worker")
    trigger_id, _ = await _seed_full_setup()
    first, second = _worker("runs-1"), _worker("runs-2")
    await _alive(first)

    with patch(INVOKE, return_value="결과") as invoke, patch(EXECUTOR_SESSION, TestSession):
        assert await triggers.hand_firing_to_workers(trigger_id) is not None
        lease = {TRIGGER_JOB: settings.chat_run_job_lease_seconds}
        async with TestSession() as db:
            claim = await service.claim(
                db, worker_id=first.worker_id, types=(TRIGGER_JOB,), lease=lease
            )
            assert claim is not None
            job = await db.get(Job, claim.job_id)
            assert job is not None
            job.lease_until = service.now() - timedelta(seconds=1)
            await db.commit()

        await _drain(second)
        assert invoke.call_count == 1

    [run] = await _runs(trigger_id)
    assert run.status == "success"


async def test_a_failed_execution_is_not_retried(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(settings, "chat_run_execution", "worker")
    trigger_id, _ = await _seed_full_setup()
    worker = _worker()
    await _alive(worker)
    assert await triggers.hand_firing_to_workers(trigger_id) is not None

    async def broken(*_: object, **__: object) -> None:
        raise RuntimeError("after the model was called")

    monkeypatch.setattr("app.agent_runtime.trigger_executor.execute_trigger", broken)
    await _drain(worker)

    [job] = await _jobs()
    assert (job.state, job.error_code, job.attempts) == ("failed", "trigger_run_failed", 1)


async def test_run_now_waits_for_the_worker_and_returns_the_run(
    client: AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(settings, "chat_run_execution", "worker")
    trigger_id, _ = await _seed_full_setup()
    worker = _worker()
    await _alive(worker)

    with (
        patch(INVOKE, return_value="지금 실행 결과") as invoke,
        patch(EXECUTOR_SESSION, TestSession),
    ):
        waiting = waiting_for_job(monkeypatch)
        request = asyncio.create_task(client.post(f"/api/triggers/{trigger_id}/run-now"))
        await asyncio.wait_for(waiting.wait(), 10)
        assert not request.done()  # the API executes nothing: it waits for the worker
        assert invoke.call_count == 0
        await _drain(worker)
        response = await asyncio.wait_for(request, 10)

    assert response.status_code == 200, response.text
    body = response.json()
    [run] = await _runs(trigger_id)
    assert (body["id"], body["status"], body["source"]) == (str(run.id), "success", "run_now")


async def test_run_now_through_a_worker_keeps_the_in_flight_conflict(
    client: AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    from tests.test_trigger_executor import _insert_running_run

    monkeypatch.setattr(settings, "chat_run_execution", "worker")
    trigger_id, agent_id = await _seed_full_setup()
    await _insert_running_run(trigger_id, agent_id)
    worker = _worker()
    await _alive(worker)

    with patch(EXECUTOR_SESSION, TestSession):
        waiting = waiting_for_job(monkeypatch)
        request = asyncio.create_task(client.post(f"/api/triggers/{trigger_id}/run-now"))
        await asyncio.wait_for(waiting.wait(), 10)
        await _drain(worker)
        response = await asyncio.wait_for(request, 10)

    assert response.status_code == 409
    assert len(await _runs(trigger_id)) == 1


async def test_a_firing_on_a_worker_is_held_to_the_company_run_limit(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from app.models.conversation import Conversation
    from app.models.conversation_run import ConversationRun
    from tests.authz.h06_support import set_tenant_limits
    from tests.authz.unit_scope_fixture import TEST_ORG_ID, TEST_TENANT_ID
    from tests.conftest import TEST_USER_ID

    monkeypatch.setattr(settings, "chat_run_execution", "worker")
    trigger_id, agent_id = await _seed_full_setup()
    async with TestSession() as db:
        conversation = Conversation(
            agent_id=agent_id,
            user_id=TEST_USER_ID,
            org_id=TEST_ORG_ID,
            tenant_id=TEST_TENANT_ID,
            agent_name_snapshot="Trigger Agent",
            last_activity_at=datetime.now(UTC).replace(tzinfo=None),
            title="chat",
        )
        db.add(conversation)
        await db.flush()
        db.add(
            ConversationRun(
                conversation_id=conversation.id,
                agent_id=agent_id,
                user_id=TEST_USER_ID,
                org_id=TEST_ORG_ID,
                tenant_id=TEST_TENANT_ID,
                source="chat",
                status="running",
                is_active=True,
            )
        )
        await db.commit()
        await set_tenant_limits(db, concurrent_run_limit=1)
    worker = _worker()
    await _alive(worker)

    with patch(INVOKE, return_value="결과") as invoke, patch(EXECUTOR_SESSION, TestSession):
        assert await triggers.hand_firing_to_workers(trigger_id) is not None
        await _drain(worker)
        assert invoke.call_count == 0

    [job] = await _jobs()
    assert job.state == "succeeded"
    assert all(run.status != "success" for run in await _runs(trigger_id))
