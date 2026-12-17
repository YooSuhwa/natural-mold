"""A trigger firing handed to the run workers: recorded by the scheduler, executed once."""

from __future__ import annotations

import asyncio
import uuid
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from unittest.mock import patch

import pytest
from fastapi import FastAPI
from httpx import AsyncClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import settings
from app.conversation_runs import site, triggers
from app.conversation_runs.site import RUN_JOB, TRIGGER_JOB
from app.dependencies import get_db
from app.jobs import registry, service
from app.jobs.worker import Worker
from app.models.agent_trigger import AgentTrigger
from app.models.agent_trigger_run import AgentTriggerRun
from app.models.job import Job
from app.scheduler import build_trigger_schedule_fingerprint
from tests.conftest import TEST_USER_ID, TestSession
from tests.job_wait_helpers import waiting_for_job
from tests.test_trigger_executor import _seed_full_setup

pytestmark = pytest.mark.usefixtures("legacy_run_executor")

INVOKE = "app.agent_runtime.trigger_executor.execute_agent_invoke"
INTERVAL = build_trigger_schedule_fingerprint("interval", {"minutes": 5})
EXECUTOR_SESSION = "app.agent_runtime.trigger_executor.async_session"


@pytest.fixture(autouse=True)
def _isolated() -> Iterator[None]:
    saved = dict(registry._TYPES)
    site.forget_workers()
    yield
    site.forget_workers()
    registry._TYPES.clear()
    registry._TYPES.update(saved)


def _worker(name: str = "runs-1", types: tuple[str, ...] = (TRIGGER_JOB,)) -> Worker:
    return Worker(worker_id=name, concurrency=2, maker=TestSession, types=types)


async def _alive(worker: Worker) -> None:
    await worker._beat_worker()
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


async def test_a_firing_runs_here_with_the_api_override(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(settings, "chat_run_execution", "api")
    trigger_id, _ = await _seed_full_setup()
    await _alive(_worker())

    assert await triggers.hand_firing_to_workers(trigger_id, INTERVAL) is None
    assert await _jobs() == []


async def test_a_firing_needs_a_worker_that_takes_trigger_jobs(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(settings, "chat_run_execution", "worker")
    trigger_id, _ = await _seed_full_setup()
    await _alive(_worker("chat-only", (RUN_JOB,)))

    assert await triggers.hand_firing_to_workers(trigger_id, INTERVAL) is None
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


async def test_worker_completion_preserves_the_leaders_next_run_time(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(settings, "chat_run_execution", "worker")
    trigger_id, _ = await _seed_full_setup()
    worker = _worker()
    await _alive(worker)
    next_run = datetime.now(UTC).replace(tzinfo=None) + timedelta(hours=1)
    async with TestSession() as db:
        trigger = await db.get(AgentTrigger, trigger_id)
        assert trigger is not None
        trigger.next_run_at = next_run
        await db.commit()
    with (
        patch(INVOKE, return_value="done"),
        patch(EXECUTOR_SESSION, TestSession),
        patch("app.scheduler.scheduler_leader_is_healthy", autospec=True, return_value=False),
    ):
        assert await triggers.hand_firing_to_workers(trigger_id, INTERVAL) is not None
        await _drain(worker)
    async with TestSession() as db:
        trigger = await db.get(AgentTrigger, trigger_id)
        assert trigger is not None and trigger.last_status == "success"
        assert trigger.next_run_at == next_run


@pytest.mark.parametrize("legacy_receipt", [False, True])
async def test_a_firing_is_not_started_again_after_its_worker_died(
    monkeypatch: pytest.MonkeyPatch,
    legacy_receipt: bool,
) -> None:
    """The model was called and the answer delivered, then the worker died before it
    could finish the job. The next worker reports that run; it calls nothing again."""
    monkeypatch.setattr(settings, "chat_run_execution", "worker")
    trigger_id, _ = await _seed_full_setup()
    first, second = _worker("runs-1"), _worker("runs-2")
    await _alive(first)

    with patch(INVOKE, return_value="보냈습니다") as invoke, patch(EXECUTOR_SESSION, TestSession):
        assert await triggers.hand_firing_to_workers(trigger_id, INTERVAL) is not None
        lease = {TRIGGER_JOB: settings.chat_run_job_lease_seconds}
        async with TestSession() as db:
            claim = await service.claim(
                db, worker_id=first.worker_id, types=(TRIGGER_JOB,), lease=lease
            )
        assert claim is not None
        from app.agent_runtime.trigger_executor import execute_trigger

        original = await execute_trigger(
            str(trigger_id), firing_id=None if legacy_receipt else claim.job_id
        )
        assert original is not None
        assert invoke.call_count == 1
        async with TestSession() as db:
            job = await db.get(Job, claim.job_id)
            assert job is not None and job.progress_note == f"run:{job.id}"
            committed = await db.get(AgentTriggerRun, original.id)
            assert committed is not None
            committed.created_at -= timedelta(minutes=5)
            if legacy_receipt:
                job.progress_note = f"run:{original.id}"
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
        assert await triggers.hand_firing_to_workers(trigger_id, INTERVAL) is not None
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

        from app.agent_runtime.trigger_executor import execute_trigger

        other = await execute_trigger(str(trigger_id))
        assert other is not None and invoke.call_count == 1
        await _drain(second)
        assert invoke.call_count == 2

    runs = await _runs(trigger_id)
    assert {run.id for run in runs} == {other.id, claim.job_id}
    assert all(run.status == "success" for run in runs)


async def test_an_unidentified_legacy_claim_is_not_executed_again(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(settings, "chat_run_execution", "worker")
    trigger_id, _ = await _seed_full_setup()
    worker = _worker()
    await _alive(worker)
    job_id = await triggers.hand_firing_to_workers(trigger_id, INTERVAL)
    assert job_id is not None
    async with TestSession() as db:
        job = await db.get(Job, job_id)
        assert job is not None
        job.state = "running"
        job.locked_by = "previous-version"
        job.attempts = 1
        job.lease_until = service.now() - timedelta(seconds=1)
        await db.commit()
    with patch(INVOKE) as invoke:
        await _drain(worker)
        invoke.assert_not_called()
    [job] = await _jobs()
    assert (job.state, job.error_code) == ("failed", "trigger_firing_uncertain")


async def test_a_failed_execution_is_not_retried(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(settings, "chat_run_execution", "worker")
    trigger_id, _ = await _seed_full_setup()
    worker = _worker()
    await _alive(worker)
    assert await triggers.hand_firing_to_workers(trigger_id, INTERVAL) is not None

    async def broken(*_: object, **__: object) -> None:
        raise RuntimeError("after the model was called")

    monkeypatch.setattr("app.agent_runtime.trigger_executor.execute_trigger", broken)
    await _drain(worker)

    [job] = await _jobs()
    assert (job.state, job.error_code, job.attempts) == ("failed", "trigger_run_failed", 1)


async def test_direct_run_now_releases_the_request_transaction_during_the_model_call(
    client: AsyncClient, test_app: FastAPI, db: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    trigger_id, _ = await _seed_full_setup()
    monkeypatch.setattr(settings, "chat_run_execution", "api")
    monkeypatch.setitem(test_app.dependency_overrides, get_db, lambda: db)
    monkeypatch.setattr(EXECUTOR_SESSION, TestSession)
    request_transactions: list[bool] = []

    async def model(*_args: object, **_kwargs: object) -> str:
        request_transactions.append(db.in_transaction())
        return "trigger answer"

    monkeypatch.setattr(INVOKE, model)
    response = await client.post(f"/api/triggers/{trigger_id}/run-now")

    assert request_transactions == [False]
    assert response.status_code == 200, response.text
    assert response.json()["status"] == "success"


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
        assert not request.done()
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
        assert await triggers.hand_firing_to_workers(trigger_id, INTERVAL) is not None
        await _drain(worker)
        assert invoke.call_count == 0

    [job] = await _jobs()
    assert job.state == "succeeded"
    assert all(run.status != "success" for run in await _runs(trigger_id))


async def test_a_scheduled_firing_that_nobody_took_in_time_is_skipped(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A backlog of old firings must not run one after another when a worker returns."""
    monkeypatch.setattr(settings, "chat_run_execution", "worker")
    trigger_id, _ = await _seed_full_setup()
    worker = _worker()
    await _alive(worker)

    with patch(INVOKE, return_value="결과") as invoke, patch(EXECUTOR_SESSION, TestSession):
        assert await triggers.hand_firing_to_workers(trigger_id, INTERVAL) is not None
        async with TestSession() as db:
            queued = await db.scalar(select(Job).where(Job.type == TRIGGER_JOB))
            assert queued is not None
            queued.created_at -= timedelta(minutes=6)
            await db.commit()
        await _drain(worker)
        assert invoke.call_count == 0

    [job] = await _jobs()
    assert job.result == {"trigger_run_id": None, "status": "skipped", "reason": "late"}
    assert await _runs(trigger_id) == []


async def _blocked_firing(
    monkeypatch: pytest.MonkeyPatch, worker: Worker, trigger_id: uuid.UUID
) -> tuple[asyncio.Event, uuid.UUID]:
    """A firing a worker is executing right now: ``(release, conversation run id)``."""
    from app.services import conversation_run_worker

    release = asyncio.Event()

    async def blocked(*_: object, **__: object) -> str:
        await release.wait()
        return "늦은 결과"

    monkeypatch.setattr(INVOKE, blocked)
    monkeypatch.setattr(EXECUTOR_SESSION, TestSession)
    assert await triggers.hand_firing_to_workers(trigger_id, INTERVAL) is not None
    assert await worker.run_once() == 1
    tasks = conversation_run_worker.get_run_task_registry()
    for _ in range(200):
        if tasks.active_run_ids():
            break
        await asyncio.sleep(0.02)
    [run_id] = tasks.active_run_ids()
    return release, run_id


async def test_a_stopped_firing_ends_its_job_at_once(monkeypatch: pytest.MonkeyPatch) -> None:
    from app.services import conversation_run_worker

    conversation_run_worker.reset_run_task_registry_for_tests(
        conversation_run_worker.RunTaskRegistry(worker_instance_id="runs-1")
    )
    monkeypatch.setattr(settings, "chat_run_execution", "worker")
    trigger_id, _ = await _seed_full_setup()
    worker = _worker()
    await _alive(worker)
    _release, run_id = await _blocked_firing(monkeypatch, worker, trigger_id)

    conversation_run_worker.get_run_task_registry().request_cancel(run_id, reason="stop")
    await asyncio.wait_for(worker.drain(), 10)

    [job] = await _jobs()
    [run] = await _runs(trigger_id)
    assert job.state == "succeeded"
    assert job.result == {"trigger_run_id": str(run.id), "status": run.status, "stopped": True}
    assert run.status != "success"


async def test_a_long_firing_on_a_worker_is_not_swept_as_stale(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The API's stale sweep runs in another process: the worker keeps the run alive."""
    from sqlalchemy import update

    from app.models.conversation_run import ConversationRun
    from app.services import agent_execution_supervision, conversation_run_worker
    from app.services.conversation_run_creation_persistence import sweep_stale_conversation_runs

    worker_tasks = conversation_run_worker.RunTaskRegistry(worker_instance_id="runs-1")
    conversation_run_worker.reset_run_task_registry_for_tests(worker_tasks)
    monkeypatch.setattr(settings, "chat_run_execution", "worker")
    monkeypatch.setattr(agent_execution_supervision, "_interval", lambda: 0.05)
    site.serve_runs(True)
    try:
        trigger_id, _ = await _seed_full_setup()
        worker = _worker()
        await _alive(worker)
        release, run_id = await _blocked_firing(monkeypatch, worker, trigger_id)
        aged = datetime.now(UTC).replace(tzinfo=None) - timedelta(seconds=600)
        async with TestSession() as db:
            await db.execute(
                update(ConversationRun)
                .where(ConversationRun.id == run_id)
                .values(heartbeat_at=aged, started_at=aged, created_at=aged)
            )
            await db.commit()
        await asyncio.sleep(0.5)

        conversation_run_worker.reset_run_task_registry_for_tests(
            conversation_run_worker.RunTaskRegistry(worker_instance_id="api-1")
        )
        await sweep_stale_conversation_runs(session_factory=TestSession)
        conversation_run_worker.reset_run_task_registry_for_tests(worker_tasks)
        async with TestSession() as db:
            run = await db.get(ConversationRun, run_id)
            assert run is not None
            assert (run.status, run.is_active) == ("running", True)

        release.set()
        await asyncio.wait_for(worker.drain(), 10)
    finally:
        site.serve_runs(False)
    [trigger_run] = await _runs(trigger_id)
    assert trigger_run.status == "success"


async def test_run_now_is_taken_back_when_the_workers_left(
    client: AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    from sqlalchemy import delete

    from app.conversation_runs import lifecycle
    from app.models.job import JobWorker

    monkeypatch.setattr(settings, "chat_run_execution", "worker")
    monkeypatch.setattr(lifecycle, "_TAKE_BACK_SECONDS", 0.2)
    trigger_id, agent_id = await _seed_full_setup()
    await _alive(_worker())
    executed: list[bool] = []

    async def here(_trigger_id: str, *, force: bool = False) -> AgentTriggerRun:
        executed.append(force)
        async with TestSession() as db:
            run = AgentTriggerRun(
                trigger_id=trigger_id,
                agent_id=agent_id,
                trigger_name_snapshot="t",
                user_id=TEST_USER_ID,
                status="success",
                source="run_now",
                input_message="뉴스 검색해줘",
            )
            db.add(run)
            await db.commit()
            return run

    monkeypatch.setattr("app.agent_runtime.trigger_executor.execute_trigger", here)
    waiting = waiting_for_job(monkeypatch)
    request = asyncio.create_task(client.post(f"/api/triggers/{trigger_id}/run-now"))
    await asyncio.wait_for(waiting.wait(), 10)
    async with TestSession() as db:
        await db.execute(delete(JobWorker))
        await db.commit()
    site.forget_workers()
    response = await asyncio.wait_for(request, 20)

    assert response.status_code == 200, response.text
    assert response.json()["status"] == "success"
    assert executed == [True]
    [job] = await _jobs()
    assert job.state == "canceled"


@pytest.mark.parametrize("enabled", [False, True])
async def test_delayed_calendar_is_pinned_by_the_scheduler_not_worker(monkeypatch, enabled):
    from app.agent_runtime.basic_tools import basis_now, calendar_range
    from app.models.conversation_run import ConversationRun
    from app.scheduler import execute_scheduled_trigger
    from app.scheduler_dispatch import scheduled_instant

    monkeypatch.setattr(settings, "chat_run_execution", "worker")
    monkeypatch.setattr(settings, "basic_tools_v2", enabled)
    monkeypatch.setattr(settings, "calculator_disabled", True)
    trigger_id, _ = await _seed_full_setup()
    worker = _worker()
    await _alive(worker)
    observed = []

    async def invoke(*args, **kwargs):
        observed.append(basis_now())
        return "완료"

    instant = datetime(2024, 3, 1, 4, 59, tzinfo=UTC)
    schedule = build_trigger_schedule_fingerprint("cron", {"timezone": "America/New_York"})
    with patch(INVOKE, side_effect=invoke), patch(EXECUTOR_SESSION, TestSession):
        token = scheduled_instant.set(instant)
        try:
            with patch("app.scheduler.scheduler_leader_is_healthy", return_value=True):
                await execute_scheduled_trigger(str(trigger_id), schedule)
        finally:
            scheduled_instant.reset(token)
        monkeypatch.setattr(settings, "basic_tools_v2", not enabled)
        monkeypatch.setattr(settings, "calculator_disabled", False)
        await _drain(worker)
    [run] = await _runs(trigger_id)
    [basis] = observed
    assert basis_now() is None
    async with TestSession() as db:
        accepted = await db.get(ConversationRun, run.conversation_run_id)
        assert accepted is not None
        metadata = accepted.metadata_json or {}
    if enabled:
        assert basis and basis.request == run.id and basis.accepted == instant
        assert calendar_range(basis, "오늘")["start_date"] == "2024-02-29"
        assert metadata["basic_tools_v2"] == [
            str(run.id),
            instant.isoformat(),
            "America/New_York",
            False,
            "scheduled",
        ]
    else:
        assert basis is None and "basic_tools_v2" not in metadata


async def test_manual_time_is_captured_at_request_not_an_inherited_schedule(client, monkeypatch):
    from app.agent_runtime.basic_tools import basis_now
    from app.scheduler_dispatch import scheduled_instant

    monkeypatch.setattr(settings, "chat_run_execution", "api")
    monkeypatch.setattr(settings, "basic_tools_v2", True)
    trigger_id, _ = await _seed_full_setup()
    observations = []

    async def invoke(*args, **kwargs):
        observations.append(basis_now())
        return "ok"

    before = datetime.now(UTC)
    token = scheduled_instant.set(datetime(2020, 1, 1, tzinfo=UTC))
    try:
        with patch(INVOKE, side_effect=invoke), patch(EXECUTOR_SESSION, TestSession):
            response = await client.post(f"/api/triggers/{trigger_id}/run-now")
    finally:
        scheduled_instant.reset(token)
    assert response.status_code == 200
    [basis] = observations
    assert basis and before <= basis.accepted <= datetime.now(UTC)
    assert not basis.scheduled and basis.zone == "Asia/Seoul"
