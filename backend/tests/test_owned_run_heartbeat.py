"""A directly executed run (a trigger, an Agent API call) lives by its own heartbeat.

The stale sweep runs on the scheduler leader and protects only the leader's own tasks. A
run executed in any other process renews its heartbeat, for the owner it still is, and
its poll survives a lost database connection.
"""

from __future__ import annotations

import asyncio
import uuid
from datetime import UTC, datetime, timedelta
from typing import Any

import asyncpg
import pytest
from sqlalchemy.exc import TimeoutError as PoolTimeoutError

from app.models.conversation_run import ConversationRun
from app.services import (
    agent_execution_runtime,
    agent_execution_supervision,
    conversation_run_service,
    conversation_run_worker,
    run_state_observer,
)
from tests.authz.agent_execution_runtime_fixture import runtime_request, seed_runtime_run
from tests.conftest import TestSession


def _ago(seconds: float) -> datetime:
    return datetime.now(UTC).replace(tzinfo=None) - timedelta(seconds=seconds)


async def _running(run_id: uuid.UUID, *, beat: datetime, worker: str = "api-1") -> None:
    async with TestSession() as db:
        row = await db.get(ConversationRun, run_id)
        assert row is not None
        row.status, row.worker_instance_id, row.heartbeat_at = "running", worker, beat
        row.started_at = beat
        await db.commit()


async def _status(run_id: uuid.UUID) -> tuple[str, datetime | None]:
    async with TestSession() as db:
        row = await db.get(ConversationRun, run_id)
        assert row is not None
        return row.status, row.heartbeat_at


@pytest.mark.asyncio
async def test_a_heartbeat_is_renewed_only_for_the_process_that_owns_the_run() -> None:
    run, _agent, _conversation = await seed_runtime_run()
    old = _ago(3600)
    await _running(run.id, beat=old, worker="api-2")

    async with TestSession() as db:
        assert not await conversation_run_service.heartbeat_run(
            db, run.id, worker_instance_id="api-1"
        )
        await db.commit()
    assert (await _status(run.id))[1] == old

    async with TestSession() as db:
        assert await conversation_run_service.heartbeat_run(db, run.id, worker_instance_id="api-2")
        await db.commit()
    beat = (await _status(run.id))[1]
    assert beat is not None and beat > old + timedelta(minutes=30)


@pytest.mark.asyncio
async def test_a_directly_executed_run_keeps_beating_outside_a_run_worker(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A trigger or Agent API run in an API that is not the leader lives by its own beat."""
    from app.conversation_runs import site

    assert not site.serving_runs()
    run, agent, conversation = await seed_runtime_run()
    monkeypatch.setattr(conversation_run_worker, "_heartbeat_interval_seconds", lambda: 0.0)
    claimed: list[datetime | None] = []

    async def operation() -> str:
        claimed.append((await _status(run.id))[1])
        async with TestSession() as db:
            row = await db.get(ConversationRun, run.id)
            assert row is not None
            row.heartbeat_at = _ago(3600)
            await db.commit()
        await asyncio.sleep(0.5)
        claimed.append((await _status(run.id))[1])
        return "done"

    result = await agent_execution_runtime.run_owned_execution(
        runtime_request(run, agent, conversation), operation
    )

    assert result == "done"
    assert claimed[1] is not None and claimed[1] > _ago(60)
    assert (await _status(run.id))[0] == "completed"


@pytest.mark.asyncio
async def test_an_owned_run_poll_retries_after_a_lost_connection(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    run, agent, conversation = await seed_runtime_run()
    await _running(run.id, beat=_ago(3600), worker="api-1")
    monkeypatch.setattr(conversation_run_worker, "_heartbeat_interval_seconds", lambda: 0.0)
    monkeypatch.setattr(run_state_observer, "_RECONNECT_SECONDS", 0.05)
    real = agent_execution_runtime.async_session
    outage: list[Exception] = [
        ConnectionRefusedError("database unreachable"),
        asyncpg.CannotConnectNowError("the database system is starting up"),
        PoolTimeoutError("QueuePool limit reached"),
    ]
    failures = len(outage)

    def flaky() -> Any:
        nonlocal failures
        if failures:
            failures -= 1
            raise outage[failures]
        return real()

    monkeypatch.setattr(agent_execution_runtime, "async_session", flaky)
    owner = agent_execution_runtime.OwnedRuntime(runtime_request(run, agent, conversation), "api-1")

    poll = asyncio.ensure_future(agent_execution_supervision.poll_cancel(owner, True))
    await asyncio.sleep(0.6)

    assert not poll.done()
    poll.cancel()
    assert failures == 0
    beat = (await _status(run.id))[1]
    assert beat is not None and beat > _ago(60)


@pytest.mark.asyncio
async def test_an_owned_run_poll_retries_when_the_driver_is_out_of_step(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """asyncpg read the server's goodbye before the socket closed, so the next statement
    raises its ``InternalClientError``. The poll, a fresh read and an idempotent beat, tries
    again on a fresh session instead of ending the run."""
    run, agent, conversation = await seed_runtime_run()
    await _running(run.id, beat=_ago(3600), worker="api-1")
    monkeypatch.setattr(conversation_run_worker, "_heartbeat_interval_seconds", lambda: 0.0)
    monkeypatch.setattr(run_state_observer, "_RECONNECT_SECONDS", 0.05)
    real = agent_execution_runtime.async_session
    failures = 1

    def out_of_step() -> Any:
        nonlocal failures
        if failures:
            failures -= 1
            raise asyncpg.InternalClientError(
                "cannot switch to state 12; another operation (2) is in progress"
            )
        return real()

    monkeypatch.setattr(agent_execution_runtime, "async_session", out_of_step)
    owner = agent_execution_runtime.OwnedRuntime(runtime_request(run, agent, conversation), "api-1")

    poll = asyncio.ensure_future(agent_execution_supervision.poll_cancel(owner, True))
    await asyncio.sleep(0.6)

    assert not poll.done()
    poll.cancel()
    assert failures == 0
    beat = (await _status(run.id))[1]
    assert beat is not None and beat > _ago(60)


@pytest.mark.asyncio
async def test_an_owned_run_poll_still_fails_on_an_error_that_is_not_a_lost_connection(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    run, agent, conversation = await seed_runtime_run()
    await _running(run.id, beat=_ago(10), worker="api-1")

    def broken() -> Any:
        raise RuntimeError("not a connection problem")

    monkeypatch.setattr(agent_execution_runtime, "async_session", broken)
    owner = agent_execution_runtime.OwnedRuntime(runtime_request(run, agent, conversation), "api-1")

    with pytest.raises(RuntimeError, match="not a connection problem"):
        await asyncio.wait_for(agent_execution_supervision.poll_cancel(owner, True), 2)


@pytest.mark.asyncio
@pytest.mark.parametrize("wakes_available", [True, False])
async def test_owned_poller_rechecks_committed_cancellation(
    monkeypatch: pytest.MonkeyPatch, wakes_available: bool
) -> None:
    """A committed wake interrupts a long wait. An unavailable listener keeps polling."""
    from unittest.mock import Mock

    from app.jobs import wake

    run, agent, conversation = await seed_runtime_run()
    await _running(run.id, beat=_ago(1))
    owner = agent_execution_runtime.OwnedRuntime(runtime_request(run, agent, conversation), "api-1")
    registry = Mock()
    monkeypatch.setattr(agent_execution_runtime, "get_run_task_registry", lambda: registry)
    monkeypatch.setattr(wake, "_listening", wakes_available)
    monkeypatch.setattr(run_state_observer, "_HEALTHY_CHECK_SECONDS", 60)
    waiting_after_read = asyncio.Event()
    wait_calls = 0
    original_wait = wake.Waiter.wait

    async def observed_wait(waiter: wake.Waiter, seconds: float) -> bool:
        nonlocal wait_calls
        wait_calls += 1
        if wait_calls == 2:
            waiting_after_read.set()
        return await original_wait(waiter, seconds)

    monkeypatch.setattr(wake.Waiter, "wait", observed_wait)
    reading = asyncio.create_task(agent_execution_supervision.poll_cancel(owner))
    try:
        await asyncio.wait_for(waiting_after_read.wait(), 2)
        async with TestSession() as db:
            row = await db.get(ConversationRun, run.id)
            assert row is not None
            if wakes_available:
                await conversation_run_service.request_cancel_run(db, row)
            else:
                row.status = "canceling"
            await db.commit()
        await asyncio.wait_for(reading, 2)
        registry.request_cancel.assert_called_once_with(run.id, reason="stop")
    finally:
        reading.cancel()
        await asyncio.gather(reading, return_exceptions=True)


@pytest.mark.asyncio
@pytest.mark.parametrize("different_owner", ["task", "worker"])
async def test_only_the_registered_owner_can_pause_for_approval(different_owner: str) -> None:
    from app.approvals import recording, service
    from tests.authz.g03_support import approval_payload

    run, agent, conversation = await seed_runtime_run()
    registry = agent_execution_runtime.get_run_task_registry()
    worker = "other-worker" if different_owner == "worker" else registry.worker_instance_id
    await _running(run.id, beat=_ago(0), worker=worker)
    registry.start_current(run.id)
    try:
        pause = recording.pause(
            run_id=run.id,
            context=runtime_request(run, agent, conversation).context,
            interrupts=[service.PendingInterrupt("approve", approval_payload())],
            origin=service.RunOrigin(),
            secret_values=(),
        )
        if different_owner == "task":
            assert not await asyncio.create_task(pause)
        else:
            assert not await pause
        assert (await _status(run.id))[0] == "running"
    finally:
        registry.discard(run.id)


@pytest.mark.asyncio
async def test_another_owners_interrupt_stops_the_superseded_execution(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from unittest.mock import Mock

    run, agent, conversation = await seed_runtime_run()
    await _running(run.id, beat=_ago(0), worker="new-owner")
    async with TestSession() as db:
        row = await db.get(ConversationRun, run.id, with_for_update=True)
        assert row is not None
        await conversation_run_service.transition_run(db, row, "interrupted", interrupt_id="pause")
        await db.commit()
    registry = Mock()
    monkeypatch.setattr(agent_execution_runtime, "get_run_task_registry", lambda: registry)
    old_owner = agent_execution_runtime.OwnedRuntime(
        runtime_request(run, agent, conversation), "old-owner"
    )
    await asyncio.wait_for(agent_execution_supervision.poll_cancel(old_owner), 2)
    registry.request_cancel.assert_called_once_with(run.id, reason="stop")
