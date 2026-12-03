"""The API leader recovers room turns independently of the native conversation queue."""

import asyncio
from collections.abc import AsyncIterator
from datetime import timedelta
from unittest.mock import AsyncMock

import pytest
from apscheduler.job import Job
from apscheduler.schedulers.asyncio import AsyncIOScheduler
from apscheduler.triggers.interval import IntervalTrigger

from app import scheduler, scheduler_runtime
from app.scheduler_job_ids import LeaderSchedulerJobId


@pytest.fixture
async def recovery_jobs(monkeypatch: pytest.MonkeyPatch) -> AsyncIterator[tuple[Job, Job]]:
    store = AsyncIOScheduler()
    monkeypatch.setattr(scheduler, "get_scheduler", lambda: store)
    store.start(paused=True)
    try:
        scheduler.register_room_work_recovery_job()
        scheduler.register_conversation_queue_recovery_job()
        room_job = store.get_job(LeaderSchedulerJobId.ROOM_WORK_RECOVERY)
        native_job = store.get_job(LeaderSchedulerJobId.CONVERSATION_QUEUE_RECOVERY)
        assert room_job is not None and native_job is not None
        for job in (room_job, native_job):
            assert job.func is scheduler_runtime.run_leader_scheduler_job
            assert isinstance(job.trigger, IntervalTrigger)
            assert job.trigger.interval == timedelta(seconds=5)
            assert job.coalesce and job.max_instances == 1
        yield room_job, native_job
    finally:
        store.shutdown(wait=False)


@pytest.mark.parametrize("failing_step", [None, "lifecycle", "commands", "peer", "rooms"])
async def test_room_job_is_fenced_and_reconciles_each_kind_of_work(
    monkeypatch: pytest.MonkeyPatch, recovery_jobs: tuple[Job, Job], failing_step: str | None
) -> None:
    calls: list[str] = []

    def observe(step: str, target: str) -> None:
        async def sweep() -> int:
            calls.append(step)
            if step == failing_step:
                raise RuntimeError(f"{step} scan interrupted")
            return 0

        monkeypatch.setattr(f"app.services.{target}", sweep)

    observe("lifecycle", "room_work_lifecycle.recover_room_assignment_lifecycle")
    observe("commands", "room_work_command_recovery.recover_room_commands")
    observe("peer", "room_peer_recovery.recover_parked_peer_children")
    observe("rooms", "room_work_recovery.recover_waiting_room_assignments")
    observe("conversations", "conversation_run_queue_worker.recover_conversation_queue")
    monkeypatch.setattr(
        scheduler_runtime,
        "scheduler_leader_is_healthy",
        AsyncMock(side_effect=[False, False, True]),
    )
    room_job, native_job = recovery_jobs
    await room_job.func(*room_job.args)
    await native_job.func(*native_job.args)
    assert calls == []
    await room_job.func(*room_job.args)
    assert calls == ["lifecycle", "commands", "peer", "rooms"]


async def test_native_queue_recovers_while_room_admission_is_blocked(
    monkeypatch: pytest.MonkeyPatch, recovery_jobs: tuple[Job, Job]
) -> None:
    entered = asyncio.Event()
    release = asyncio.Event()

    async def blocked_admission() -> None:
        entered.set()
        await release.wait()

    monkeypatch.setattr(
        scheduler_runtime, "scheduler_leader_is_healthy", AsyncMock(return_value=True)
    )
    monkeypatch.setattr(
        "app.services.room_work_lifecycle.recover_room_assignment_lifecycle", AsyncMock()
    )
    monkeypatch.setattr(
        "app.services.room_work_command_recovery.recover_room_commands", AsyncMock()
    )
    monkeypatch.setattr(
        "app.services.room_work_recovery.recover_waiting_room_assignments", blocked_admission
    )
    monkeypatch.setattr("app.services.room_peer_recovery.recover_parked_peer_children", AsyncMock())
    recover_conversations = AsyncMock()
    monkeypatch.setattr(
        "app.services.conversation_run_queue_worker.recover_conversation_queue",
        recover_conversations,
    )
    room_job, native_job = recovery_jobs
    async with asyncio.timeout(5), asyncio.TaskGroup() as group:
        room_tick = group.create_task(room_job.func(*room_job.args))
        await entered.wait()
        await native_job.func(*native_job.args)
        recover_conversations.assert_awaited_once_with()
        assert not room_tick.done()
        release.set()
