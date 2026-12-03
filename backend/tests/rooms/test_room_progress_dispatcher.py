"""Worker-local coalescing, bounded recovery and leader job ownership for Room progress."""

import asyncio
from uuid import UUID, uuid4

import pytest
from apscheduler.schedulers.asyncio import AsyncIOScheduler

from app import scheduler, scheduler_runtime
from app.authz.org_context import OrgContext
from app.chat_recovery.fence import RunFence, current_run_fence, run_fence_scope
from app.scheduler_job_ids import LeaderSchedulerJobId
from app.services import room_progress_dispatcher as progress


async def test_flushed_workers_recover_once_per_dirty_turn_with_new_authority(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    actor = OrgContext(tenant_id=uuid4(), org_id=uuid4(), user_id=uuid4())
    run_id = uuid4()
    fence = RunFence(run_id, "worker", 2, uuid4(), actor, uuid4())
    dispatcher = progress.RoomProgressDispatcher(concurrency=1, capacity=2)
    monkeypatch.setattr(progress, "_dispatcher", dispatcher)
    monkeypatch.setattr(progress, "room_text_commands_available", lambda: True)
    entered, resume = asyncio.Event(), asyncio.Event()
    calls: list[tuple[UUID, int]] = []

    async def hold(requester: OrgContext, run: UUID, generation: int) -> None:
        assert requester == actor and current_run_fence() is None
        calls.append((run, generation))
        entered.set()
        await resume.wait()

    monkeypatch.setattr(progress, "_recover", hold)
    other = [uuid4() for _ in range(16)]
    async with asyncio.timeout(5):
        with run_fence_scope(fence):
            progress.notify_room_progress(actor, run_id, 2)
            await entered.wait()
            for _ in range(20):
                progress.notify_room_progress(actor, run_id, 2)
            assert len(dispatcher.active) == 1 and len(dispatcher.dirty) == 1
        resume.set()
        while dispatcher.active:
            await asyncio.gather(*dispatcher.active.values())
        assert calls == [(run_id, 2)] * 2
        entered.clear()
        resume.clear()
        for run in other:
            progress.notify_room_progress(actor, run, 1)
        await entered.wait()
        assert len(dispatcher.pending) == dispatcher.capacity
        assert len(dispatcher.active) == dispatcher.concurrency
        await dispatcher.close()
        assert not dispatcher.active and not dispatcher.dirty and not dispatcher.pending
        progress.notify_room_progress(actor, other[-1], 1)
        assert not dispatcher.active


async def test_scheduler_does_not_spin_on_same_unaccepted_chunk(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    actor = OrgContext(tenant_id=uuid4(), org_id=uuid4(), user_id=uuid4())
    work = (actor, uuid4(), 1)
    calls: list[int] = []

    async def record(_requester: OrgContext, _run: UUID, generation: int) -> None:
        calls.append(generation)

    monkeypatch.setattr(progress, "_recover", record)
    dispatcher = progress.RoomProgressDispatcher()
    dispatcher.submit(work, horizon=3)
    await asyncio.gather(*dispatcher.active.values())
    dispatcher.submit(work, horizon=3)
    assert not dispatcher.active
    dispatcher.submit(work, horizon=5)
    await asyncio.gather(*dispatcher.active.values())
    # A newer fenced commit wakes immediately even without a leader scan.
    dispatcher.submit(work)
    await asyncio.gather(*dispatcher.active.values())
    assert calls == [1] * 3
    await dispatcher.close()


async def test_one_second_recovery_runs_only_on_a_healthy_leader(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    store = AsyncIOScheduler()
    store.start(paused=True)
    monkeypatch.setattr(scheduler, "get_scheduler", lambda: store)
    calls: list[str] = []

    async def recover() -> None:
        calls.append("checked")

    healthy = False

    async def leader() -> bool:
        return healthy

    monkeypatch.setattr(scheduler_runtime, "scheduler_leader_is_healthy", leader)
    monkeypatch.setattr(progress, "recover_room_progresses", recover)
    try:
        scheduler.register_room_publication_jobs()
        job = store.get_job(LeaderSchedulerJobId.ROOM_PROGRESS_PROJECTION)
        assert job is not None and job.trigger.interval.total_seconds() == 1
        assert job.max_instances == 1 and job.coalesce
        await job.func(*job.args)
        assert not calls
        healthy = True
        await job.func(*job.args)
        assert calls == ["checked"]
    finally:
        store.shutdown()
