"""Fast takeover of an enrolled chat, without shortening any other run's life.

* Only an enrolled chat (``owner_generation > 0``) is judged on the takeover threshold;
  an ordinary run of the same age is left alone and scheduled lateness keeps its bound.
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta
from typing import Any
from unittest.mock import patch

import pytest
from apscheduler.jobstores.memory import MemoryJobStore
from apscheduler.schedulers.asyncio import AsyncIOScheduler

from app.chat_recovery import timing
from app.config import settings
from app.conversation_runs import triggers
from app.models.conversation_run import ConversationRun
from app.services import (
    conversation_run_recovery,
    conversation_run_service,
    conversation_run_transitions,
)
from tests.authz.agent_execution_runtime_fixture import seed_runtime_run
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


def test_the_takeover_threshold_is_its_own_setting_and_never_above_the_general_one(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    assert settings.chat_run_stale_after_seconds == 300
    assert timing.takeover_seconds() == 75
    monkeypatch.setattr(settings, "chat_run_stale_after_seconds", 40)
    assert timing.takeover_seconds() == 40


def test_scheduled_lateness_keeps_the_general_threshold() -> None:
    assert timedelta(seconds=300) == triggers._LATE


def test_an_enrolled_run_beats_within_a_third_of_its_takeover_threshold(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    assert conversation_run_transitions._heartbeat_interval_seconds() == 30
    assert conversation_run_transitions._enrolled_heartbeat_seconds(30) == 25
    # A shorter general interval (a test, a worker lease) is never lengthened.
    assert conversation_run_transitions._enrolled_heartbeat_seconds(0.01) == 0.01
    monkeypatch.setattr(settings, "chat_run_recovery_stale_after_seconds", 15)
    assert conversation_run_transitions._enrolled_heartbeat_seconds(30) == 5


@pytest.mark.asyncio
async def test_the_stale_sweep_judges_only_enrolled_chats_on_the_takeover_threshold(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # An ordinary run that last beat 100 s ago: past the takeover threshold, not stale.
    run, _agent, _conversation = await seed_runtime_run()
    await _running(run.id, beat=_ago(100))
    seen: list[datetime] = []

    async def recover(*, session_factory: Any, stale_before: datetime, **_: Any) -> int:
        seen.append(stale_before)
        return 0

    monkeypatch.setattr(conversation_run_recovery, "recover_stale_chat_runs", recover)

    await conversation_run_service.sweep_stale_conversation_runs(session_factory=TestSession)

    assert (await _status(run.id))[0] == "running"
    (recovery_before,) = seen
    assert _ago(80) < recovery_before < _ago(70)

    # The same run past the general threshold goes stale as before.
    await _running(run.id, beat=_ago(400))
    await conversation_run_service.sweep_stale_conversation_runs(session_factory=TestSession)
    assert (await _status(run.id))[0] == "stale"


@pytest.mark.asyncio
async def test_the_short_sweep_takes_over_an_enrolled_chat_and_leaves_other_runs(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    run, _agent, _conversation = await seed_runtime_run()
    await _running(run.id, beat=_ago(100))
    taken: list[uuid.UUID] = []

    async def recover(row: Any, **_: Any) -> bool:
        taken.append(row.id)
        return True

    monkeypatch.setattr(conversation_run_recovery, "_recover", recover)

    # Not enrolled: the short sweep does not see it.
    await conversation_run_recovery.sweep_recoverable_chat_runs(session_factory=TestSession)
    assert taken == []

    async with TestSession() as db:
        row = await db.get(ConversationRun, run.id)
        assert row is not None
        row.owner_generation, row.owner_token = 1, uuid.uuid4()
        row.heartbeat_at = _ago(50)
        await db.commit()
    # Enrolled and still beating within the threshold: left to its owner.
    await conversation_run_recovery.sweep_recoverable_chat_runs(session_factory=TestSession)
    assert taken == []

    await _running(run.id, beat=_ago(100))
    await conversation_run_recovery.sweep_recoverable_chat_runs(session_factory=TestSession)
    assert taken == [run.id]


@pytest.mark.asyncio
async def test_the_short_sweep_survives_a_failed_round(monkeypatch: pytest.MonkeyPatch) -> None:
    async def broken(**_: Any) -> int:
        raise OSError("connection lost")

    monkeypatch.setattr(conversation_run_recovery, "recover_stale_chat_runs", broken)

    await conversation_run_recovery.sweep_recoverable_chat_runs(session_factory=TestSession)


@pytest.mark.asyncio
async def test_the_short_sweep_is_scheduled_only_while_recovery_is_on(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import app.scheduler as scheduler

    local = AsyncIOScheduler(jobstores={"default": MemoryJobStore()})
    local.start(paused=True)
    try:
        with patch("app.scheduler.get_scheduler", return_value=local):
            monkeypatch.setattr(settings, "chat_run_recovery_enabled", False)
            scheduler.register_conversation_run_stale_sweep_job()
            assert local.get_job(scheduler.CHAT_RUN_RECOVERY_SWEEP_JOB_ID) is None
            general = local.get_job(scheduler.CONVERSATION_RUN_STALE_SWEEP_JOB_ID)
            assert general is not None and general.trigger.interval.total_seconds() == 60

            monkeypatch.setattr(settings, "chat_run_recovery_enabled", True)
            scheduler.register_conversation_run_stale_sweep_job()
            job = local.get_job(scheduler.CHAT_RUN_RECOVERY_SWEEP_JOB_ID)
            assert job is not None and job.trigger.interval.total_seconds() == 15
            general = local.get_job(scheduler.CONVERSATION_RUN_STALE_SWEEP_JOB_ID)
            assert general is not None and general.trigger.interval.total_seconds() == 60

            # Switched off again: a job left in a persistent store is removed.
            monkeypatch.setattr(settings, "chat_run_recovery_enabled", False)
            scheduler.register_conversation_run_stale_sweep_job()
            assert local.get_job(scheduler.CHAT_RUN_RECOVERY_SWEEP_JOB_ID) is None
    finally:
        local.shutdown(wait=False)
