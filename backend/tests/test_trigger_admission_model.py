from collections import deque
from datetime import UTC, datetime, timedelta
from unittest.mock import AsyncMock

import pytest
from sqlalchemy import select

from app import scheduler
from app.config import settings
from app.conversation_runs import site
from app.models.job import Job
from tests.conftest import TestSession
from tests.test_trigger_executor import _seed_full_setup
from tests.test_trigger_run_jobs import _alive, _worker


type AdmissionState = tuple[tuple[str, ...], frozenset[int]]


def check_admissions(dates: tuple[str, ...], keys: tuple[str | None, ...]) -> int:
    actors = range(len(keys))
    initial = (("lookup",) * len(keys), frozenset[int]())
    queue: deque[tuple[AdmissionState, tuple[str, ...]]] = deque([(initial, ())])
    seen = {initial}
    terminals = 0
    while queue:
        (phases, rows), trace = queue.popleft()
        committed = {dates[i] for i in rows}
        assert len(committed) == len(rows), f"duplicate scheduled date: {' -> '.join(trace)}"
        if all(phase == "done" for phase in phases):
            assert committed == set(dates), f"lost scheduled date: {' -> '.join(trace)}"
            terminals += 1
            continue
        enabled = False
        for i, phase in enumerate(phases):
            if phase == "done":
                continue
            matches = {j for j in actors if keys[i] is not None and keys[i] == keys[j]}
            new_rows = rows
            if phase == "lookup":
                after = "done" if rows & matches else "insert"
            elif phase == "insert":
                if any(phases[j] == "commit" for j in matches):
                    continue
                after = "done" if rows & matches else "commit"
            else:
                after = "done"
                new_rows = rows | {i}
            enabled = True
            state = (phases[:i] + (after,) + phases[i + 1 :], new_rows)
            if state not in seen:
                seen.add(state)
                queue.append((state, (*trace, f"callback {i} {phase}")))
        assert enabled, f"admission deadlock: {' -> '.join(trace)}"
    assert terminals
    return len(seen)


async def test_reconciled_date_and_reschedule_admit_each_occurrence_once(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(settings, "chat_run_execution", "worker")
    monkeypatch.setattr(scheduler, "scheduler_leader_is_healthy", AsyncMock(return_value=True))
    trigger_id, _ = await _seed_full_setup()
    await _alive(_worker())
    first = datetime.now(UTC)
    dates = tuple((first + timedelta(days=days)).isoformat() for days in (0, 0, 1))
    keys: list[str | None] = []
    try:
        for date in dates:
            fingerprint = scheduler.build_trigger_schedule_fingerprint(
                "one_time", {"scheduled_at": date, "timezone": "UTC"}
            )
            await scheduler.execute_scheduled_trigger(str(trigger_id), fingerprint)
            async with TestSession() as db:
                job = (
                    await db.scalars(select(Job).where(Job.resource_id == str(trigger_id)))
                ).one()
                keys.append(job.idempotency_key)
                await db.delete(job)
                await db.commit()
        print(f"{check_admissions(dates, tuple(keys))} reachable admission states")
    finally:
        site.forget_workers()
