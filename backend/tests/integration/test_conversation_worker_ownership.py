"""PostgreSQL row locks and attempt fencing for the durable conversation worker."""

import asyncio
import uuid
from datetime import timedelta

import pytest

from app.jobs import service
from app.models.job import Job
from tests.authz.unit_scope_fixture import unit_context
from tests.integration.test_conversation_queue_concurrency import (
    _postgres_session_factory,
    _seed_conversation,
)

pytestmark = pytest.mark.integration


async def test_reclaimed_lease_rejects_the_previous_attempt_even_for_the_same_worker_id() -> None:
    sessions, engine = _postgres_session_factory()
    try:
        user, _, _ = await _seed_conversation(sessions)
        job_type = f"test.reclaim.{uuid.uuid4().hex}"
        async with sessions() as db:
            job = await service.enqueue(
                db,
                unit_context(user),
                service.EnqueueRequest(job_type, {}, max_attempts=2),
                actor_id=user,
            )
            await db.commit()
            first = await service.claim(db, worker_id="same", types=(job_type,), lease={})
            assert first and first.job_id == job.id
        async with sessions() as replacement:
            row = await replacement.get(Job, job.id, with_for_update=True)
            assert row
            row.lease_until = service.now() - timedelta(seconds=1)
            await replacement.commit()
            # Keep the replacement's row lock while the old attempt tries to finish.
            row = await replacement.get(Job, job.id, with_for_update=True)
            assert row
            waiting = asyncio.Event()

            async def old_finish() -> bool:
                async with sessions() as old:
                    waiting.set()
                    return await service.succeed(old, job.id, "same", {}, attempt=first.attempt)

            pending = asyncio.create_task(old_finish())
            await waiting.wait()
            next_claim = await service.claim(
                replacement, worker_id="same", types=(job_type,), lease={}
            )
            assert next_claim and next_claim.attempt == first.attempt + 1
            assert not await asyncio.wait_for(pending, 5)
        async with sessions() as db:
            assert await service.heartbeat(db, job.id, "same", lease_seconds=30, attempt=1) is None
            assert not await service.canceled(db, job.id, "same", attempt=1)
            assert (
                await service.fail(
                    db, job.id, "same", code="old", message="", retry=False, attempt=1
                )
                is None
            )
            assert await service.succeed(db, job.id, "same", {"winner": 2}, attempt=2)
            final = await db.get(Job, job.id)
            assert final and final.result == {"winner": 2} and final.state == "succeeded"
    finally:
        await engine.dispose()


async def test_a_blocked_database_heartbeat_cannot_extend_a_chat_lease_in_memory(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from dataclasses import replace

    from app.conversation_runs.site import RUN_JOB
    from app.jobs import registry
    from app.jobs.context import JobContext
    from app.jobs.worker import Worker

    sessions, engine = _postgres_session_factory()
    try:
        user, _, _ = await _seed_conversation(sessions)
        worker = Worker(worker_id="blocked-heartbeat", maker=sessions, types=(RUN_JOB,))
        job_type = registry.get(RUN_JOB)
        assert job_type
        active, lost = asyncio.Event(), asyncio.Event()

        async def running(context: JobContext) -> dict[str, bool]:
            active.set()
            await context.lease_lost.wait()
            lost.set()
            return {"lease_lost": True}

        monkeypatch.setitem(
            registry._TYPES, RUN_JOB, replace(job_type, handler=running, lease_seconds=3)
        )
        async with sessions() as db:
            job = await service.enqueue(
                db, unit_context(user), service.EnqueueRequest(RUN_JOB, {}), actor_id=user
            )
            job.state, job.attempts, job.locked_by = "running", 1, worker.worker_id
            until = service.now() + timedelta(seconds=3)
            job.lease_until = until
            claim = service.Claim(job.id, job.tenant_id, job.org_id, user, RUN_JOB, 1, until)
            await db.commit()
        async with sessions() as blocker:
            await blocker.get(Job, job.id, with_for_update=True)
            handler = asyncio.create_task(worker._run(claim))
            try:
                await asyncio.wait_for(active.wait(), 2)
                # The real heartbeat UPDATE cannot acquire its row, yet the chat handler
                # must observe the last confirmed lease deadline and stop.
                await asyncio.wait_for(lost.wait(), 5)
                await asyncio.wait_for(handler, 3)
                still_running = await blocker.get(Job, job.id)
                assert (
                    still_running and still_running.state == "running" and not still_running.result
                )
            finally:
                await blocker.rollback()
                if not handler.done():
                    handler.cancel()
                    await asyncio.gather(handler, return_exceptions=True)
    finally:
        await engine.dispose()
