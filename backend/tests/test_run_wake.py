"""Waiting for a run and waking its readers: a wake is a hint, the database is the answer."""

from __future__ import annotations

import asyncio
import uuid
from collections.abc import AsyncGenerator, Iterator
from typing import Any

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.conversation_runs import lifecycle
from app.conversation_runs.lifecycle import wait_run
from app.jobs import registry, service, wake
from app.jobs.context import JobContext
from app.jobs.registry import JobType
from app.jobs.worker import Worker
from app.models.conversation_run import ConversationRun
from app.models.job import Job
from app.services import (
    conversation_run_queue_service,
    conversation_run_queue_worker,
    conversation_run_service,
    conversation_run_worker,
)
from tests.authz.org_context_fixture import org_fixture as org_fixture
from tests.authz.private_scope_fixture import private_scopes as private_scopes
from tests.authz.unit_scope_fixture import unit_context
from tests.conftest import TEST_USER_ID, TestSession
from tests.integration._seed import seed_conversation_with_agent

OWNER = unit_context(TEST_USER_ID)


@pytest.fixture(autouse=True)
def _isolated() -> Iterator[None]:
    saved = dict(registry._TYPES)  # noqa: SLF001
    conversation_run_worker.reset_run_task_registry_for_tests(
        conversation_run_worker.RunTaskRegistry(worker_instance_id="this-process")
    )
    yield
    registry._TYPES.clear()  # noqa: SLF001
    registry._TYPES.update(saved)  # noqa: SLF001


async def _started_run(
    db: AsyncSession,
    monkeypatch: pytest.MonkeyPatch,
    release: asyncio.Event,
    *,
    started: asyncio.Event | None = None,
) -> tuple[uuid.UUID, uuid.UUID]:
    """A run that executes in this process until ``release`` is set."""

    async def executor(_cfg: Any, _payload: Any, **_: Any) -> AsyncGenerator[str, None]:
        if started is not None:
            started.set()
        await release.wait()
        if False:
            yield ""

    monkeypatch.setattr(conversation_run_queue_worker, "execute_agent_stream_langgraph", executor)
    conversation_id = await seed_conversation_with_agent()
    await conversation_run_queue_service.enqueue_input(
        db,
        conversation_id=conversation_id,
        context=OWNER,
        client_request_id=str(uuid.uuid4()),
        source="chat",
        input_payload={"messages": [{"role": "user", "content": "요약해줘"}]},
        attachment_ids=[],
        checkpoint_id=None,
        priority=0,
    )
    await db.commit()
    await conversation_run_queue_worker.dispatch_next_for_conversation(conversation_id)
    [run_id] = conversation_run_worker.get_run_task_registry().active_run_ids()
    return conversation_id, run_id


async def test_a_wake_is_sent_at_commit_and_never_on_rollback(db: AsyncSession) -> None:
    key = uuid.uuid4()
    with wake.Waiter(key) as waiter:
        await wake.announce(db, key)
        assert await waiter.wait(0.05) is False  # nothing was committed yet
        await db.commit()
        assert await waiter.wait(0.05) is True

        await wake.announce(db, key)
        await db.rollback()
        assert await waiter.wait(0.05) is False

        # The rolled back announcement did not use up the next one.
        await wake.announce(db, key)
        await db.commit()
        assert await waiter.wait(0.05) is True


async def test_a_commit_between_read_and_sleep_still_wakes(db: AsyncSession) -> None:
    key = uuid.uuid4()
    with wake.Waiter(key) as waiter:
        await wake.announce(db, key)
        await db.commit()  # the reader was reading, not sleeping
        assert await waiter.wait(5) is True
        assert await waiter.wait(0.01) is False  # one commit wakes once


async def test_wait_run_returns_when_the_run_has_ended(
    db: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    release = asyncio.Event()
    conversation_id, run_id = await _started_run(db, monkeypatch, release)
    # The slow timer would not fire within this test: only the commit's wake ends the wait.
    monkeypatch.setattr(lifecycle, "_UNHEARD_SECONDS", 30.0)

    waiting = asyncio.create_task(wait_run(OWNER, run_id, seconds=20, sessions=TestSession))
    await asyncio.sleep(0.05)
    assert not waiting.done()
    release.set()
    outcome = await asyncio.wait_for(waiting, 5)

    assert outcome is not None
    assert (outcome.conversation_id, outcome.status, outcome.ended) == (
        conversation_id,
        "completed",
        True,
    )


async def test_wait_run_reads_again_when_no_wake_arrives(
    db: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Another API instance whose listener is down: the run row is still the answer."""
    release = asyncio.Event()
    _, run_id = await _started_run(db, monkeypatch, release)

    async def lost(_db: AsyncSession, _key: object) -> None:
        return None

    monkeypatch.setattr(wake, "announce", lost)
    monkeypatch.setattr(lifecycle, "_UNHEARD_SECONDS", 0.05)
    waiting = asyncio.create_task(wait_run(OWNER, run_id, seconds=20, sessions=TestSession))
    await asyncio.sleep(0.05)
    release.set()

    outcome = await asyncio.wait_for(waiting, 5)
    assert outcome is not None and outcome.status == "completed"


async def test_wait_run_reports_a_run_that_is_still_working(
    db: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    started, release = asyncio.Event(), asyncio.Event()
    _, run_id = await _started_run(db, monkeypatch, release, started=started)
    try:
        # The executor is entered only after the worker commits the running state.
        await asyncio.wait_for(started.wait(), 10)
        outcome = await wait_run(OWNER, run_id, seconds=0.1, sessions=TestSession)
        assert outcome is not None
        assert (outcome.status, outcome.ended) == ("running", False)
        # Someone else's scope has no such run, whatever its state.
        stranger = unit_context(uuid.uuid4())
        assert await wait_run(stranger, run_id, seconds=0.1, sessions=TestSession) is None
    finally:
        release.set()
        task = conversation_run_worker.get_run_task_registry().get(run_id)
        if task is not None:
            await task


async def test_a_run_transition_wakes_its_conversation(
    db: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    release = asyncio.Event()
    conversation_id, run_id = await _started_run(db, monkeypatch, release)
    with wake.Waiter(conversation_id) as waiter:
        async with TestSession() as other:
            run = await other.scalar(
                select(ConversationRun).where(ConversationRun.id == run_id).with_for_update()
            )
            assert run is not None
            await conversation_run_service.request_cancel_run(other, run)
            await other.commit()
        assert await waiter.wait(5) is True
    release.set()
    task = conversation_run_worker.get_run_task_registry().get(run_id)
    if task is not None:
        await asyncio.gather(task, return_exceptions=True)


async def test_an_enqueued_job_is_claimed_without_waiting_for_the_poll(db: AsyncSession) -> None:
    done = asyncio.Event()

    async def handler(_context: JobContext) -> dict[str, Any]:
        done.set()
        return {}

    registry.register(JobType("test.wake", handler))
    worker = Worker(worker_id="wake-1", poll_seconds=60, maker=TestSession, types=("test.wake",))
    serving = asyncio.create_task(worker.run_forever())
    try:
        await asyncio.sleep(0.2)  # the worker found nothing and sleeps on its long timer
        await service.enqueue(
            db, OWNER, service.EnqueueRequest("test.wake", {}), actor_id=OWNER.user_id
        )
        await db.commit()
        await asyncio.wait_for(done.wait(), 5)
    finally:
        worker.stop()
        await asyncio.wait_for(serving, 5)
    assert (await db.scalar(select(Job.state).where(Job.type == "test.wake"))) == "succeeded"


async def test_a_savepoint_neither_sends_nor_drops_a_wake(db: AsyncSession) -> None:
    key = uuid.uuid4()
    with wake.Waiter(key) as waiter:
        await wake.announce(db, key)
        async with db.begin_nested():
            pass  # a savepoint released: nothing is committed yet
        assert await waiter.wait(0.05) is False
        try:
            async with db.begin_nested():
                raise RuntimeError("the savepoint rolls back, the transaction goes on")
        except RuntimeError:
            pass
        await db.commit()
        assert await waiter.wait(0.05) is True


async def test_a_job_nobody_can_take_is_taken_back(db: AsyncSession) -> None:
    from app.conversation_runs import site
    from app.conversation_runs.lifecycle import wait_handed_job

    async def handler(_context: JobContext) -> dict[str, Any]:
        return {}

    registry.register(JobType("test.handed", handler))
    site.forget_workers()
    job = await service.enqueue(
        db, OWNER, service.EnqueueRequest("test.handed", {}), actor_id=OWNER.user_id
    )
    await db.commit()

    # No worker takes this type: the waiter takes the job back instead of waiting forever.
    assert await wait_handed_job(db, job, platform=TestSession, seconds=30) is None
    assert (await db.scalar(select(Job.state).where(Job.id == job.id))) == "canceled"

    # With a live worker for the type the waiter keeps waiting for it.
    worker = Worker(worker_id="handed-1", maker=TestSession, types=("test.handed",))
    await worker._beat_worker()  # noqa: SLF001 - what the worker loop does every poll
    site.forget_workers()
    job = await service.enqueue(
        db, OWNER, service.EnqueueRequest("test.handed", {}), actor_id=OWNER.user_id
    )
    await db.commit()
    waiting = asyncio.create_task(wait_handed_job(db, job, platform=TestSession, seconds=30))
    await asyncio.sleep(0.1)
    assert not waiting.done()
    assert await worker.run_once() == 1
    await worker.drain()
    ended = await asyncio.wait_for(waiting, 5)
    assert ended is not None and ended.state == "succeeded"
    site.forget_workers()


async def test_only_committed_savepoint_keys_wake_local_readers(db: AsyncSession) -> None:
    rolled_back, released = uuid.uuid4(), uuid.uuid4()
    with wake.Waiter(rolled_back) as discarded, wake.Waiter(released) as committed:
        savepoint = await db.begin_nested()
        await wake.announce(db, rolled_back)
        await savepoint.rollback()
        async with db.begin_nested():
            await wake.announce(db, released)
        assert not await committed.wait(0.05)
        await db.commit()
        assert await committed.wait(0.05)
        assert not await discarded.wait(0.05)
