"""A one-time firing is admitted once even if the scheduler submits its date again."""

from datetime import UTC, datetime, timedelta
from unittest.mock import AsyncMock

import pytest
from sqlalchemy import select

from app import scheduler
from app.config import settings
from app.conversation_runs import site
from app.models.agent_trigger import AgentTrigger
from app.models.job import Job
from tests.conftest import TestSession
from tests.test_trigger_executor import _seed_full_setup
from tests.test_trigger_run_jobs import _alive, _drain, _worker


async def test_repeat_date_uses_one_job_and_a_rescheduled_date_gets_its_own(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(settings, "chat_run_execution", "worker")
    monkeypatch.setattr(scheduler, "scheduler_leader_is_healthy", AsyncMock(return_value=True))
    trigger_id, _ = await _seed_full_setup()
    await _alive(_worker())
    first = datetime.now(UTC)
    try:
        for instant in (first, first, first + timedelta(days=1)):
            fingerprint = scheduler.build_trigger_schedule_fingerprint(
                "one_time", {"scheduled_at": instant.isoformat(), "timezone": "UTC"}
            )
            await scheduler.execute_scheduled_trigger(str(trigger_id), fingerprint)
        monkeypatch.setattr(settings, "chat_run_execution", "api")
        direct = AsyncMock()
        monkeypatch.setattr("app.agent_runtime.trigger_executor.execute_trigger", direct)
        await scheduler.execute_scheduled_trigger(str(trigger_id), fingerprint)
        direct.assert_not_awaited()
        async with TestSession() as db:
            jobs = list(await db.scalars(select(Job).where(Job.resource_id == str(trigger_id))))
        assert len(jobs) == 2
    finally:
        site.forget_workers()


@pytest.mark.parametrize("rescheduled", [False, True])
async def test_a_late_date_closes_only_the_original_schedule(
    rescheduled: bool,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(settings, "chat_run_execution", "worker")
    monkeypatch.setattr(scheduler, "scheduler_leader_is_healthy", AsyncMock(return_value=True))
    trigger_id, _ = await _seed_full_setup()
    worker = _worker()
    await _alive(worker)
    now = datetime.now(UTC)
    expired = (now - timedelta(minutes=6)).isoformat()
    schedule = (now + timedelta(days=1)).isoformat() if rescheduled else expired
    try:
        await scheduler.execute_scheduled_trigger(
            str(trigger_id),
            scheduler.build_trigger_schedule_fingerprint(
                "one_time", {"scheduled_at": expired, "timezone": "UTC"}
            ),
        )
        async with TestSession() as db:
            trigger = await db.get(AgentTrigger, trigger_id)
            job = await db.scalar(select(Job).where(Job.resource_id == str(trigger_id)))
            assert trigger is not None and job is not None
            trigger.trigger_type = "one_time"
            trigger.schedule_config = {"scheduled_at": schedule}
            job.created_at -= timedelta(minutes=6)
            await db.commit()
        await _drain(worker)
        async with TestSession() as db:
            trigger = await db.get(AgentTrigger, trigger_id)
            assert trigger is not None
            assert (trigger.status, trigger.last_status) == (
                ("active", None) if rescheduled else ("completed", "skipped")
            )
    finally:
        site.forget_workers()


async def test_incomplete_one_time_schedule_cannot_enqueue_an_unkeyed_job(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(settings, "chat_run_execution", "worker")
    monkeypatch.setattr(scheduler, "scheduler_leader_is_healthy", AsyncMock(return_value=True))
    trigger_id, _ = await _seed_full_setup()
    await _alive(_worker())
    try:
        fingerprint = scheduler.build_trigger_schedule_fingerprint("one_time", {})
        with pytest.raises(ValueError, match="persisted scheduled_at"):
            await scheduler.execute_scheduled_trigger(str(trigger_id), fingerprint)
        async with TestSession() as db:
            assert await db.scalar(select(Job.id).where(Job.resource_id == str(trigger_id))) is None
    finally:
        site.forget_workers()
