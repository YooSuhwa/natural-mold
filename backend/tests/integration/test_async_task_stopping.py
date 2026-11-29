"""An async task's cancellation and execution budget survive transitions between runs."""

import asyncio
from collections.abc import Callable
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import text

from app.async_tasks import results, service
from app.database import tenant_session
from app.models.conversation_run import ConversationRun
from app.services.conversation_run_queue_service import claim_next_input
from app.services.conversation_run_state import transition_run
from tests.integration.test_async_task_concurrency import Family
from tests.integration.test_async_task_concurrency import family as family
from tests.integration.test_async_task_concurrency import lab as lab

pytestmark = [pytest.mark.integration, pytest.mark.asyncio]


async def test_cancel_a_follow_up_between_runs(
    family: Family, record_property: Callable[[str, str], None]
) -> None:
    ctx = family.scope.context
    async with tenant_session(ctx, maker=family.sessions) as db:
        view, _ = await service.start_task(db, family.scope, family.target, "First", "one")
        job = view.job
        await db.commit()
        run = await db.get(ConversationRun, job.child_run_id)
        assert run is not None
        await transition_run(db, run, "running", worker_instance_id="worker-a")
        await transition_run(db, run, "completed")
        await db.commit()
        # A completed run still owes its parent a result. Canceling that run is a no-op.
        await service.cancel_task(db, family.scope, job.id)
        await db.commit()
        assert job.result_owed and job.cancel_requested_at is None
        _, receipt, _ = await service.update_task(db, family.scope, job.id, "Second", "two")
        await db.commit()
        assert receipt.queued is not None
        record_property("job_id", str(job.id))
        record_property("completed_run_id", str(run.id))
        record_property("pending_input_id", str(receipt.queued.id))
        # Hold the same job lock taken by the cancel endpoint, and wait until a second
        # PostgreSQL session is demonstrably blocked trying to claim its queued input.
        await service.get_task(db, family.scope, job.id, lock=True)

        contender_pid: asyncio.Future[int] = asyncio.get_running_loop().create_future()

        async def competing_claim() -> bool:
            async with tenant_session(ctx, maker=family.sessions) as other:
                contender_pid.set_result(
                    (await other.execute(text("SELECT pg_backend_pid()"))).scalar_one()
                )
                picked = await claim_next_input(
                    other, conversation_id=job.child_conversation_id, context=ctx
                )
                await other.commit()
                return picked is not None

        async with asyncio.timeout(10), asyncio.TaskGroup() as group:
            contender = group.create_task(competing_claim())
            pid = await contender_pid
            blocked = text("SELECT pg_backend_pid() = ANY(pg_blocking_pids(:pid))")
            while not await db.scalar(blocked, {"pid": pid}):
                assert not contender.done(), "the queue claim did not wait for cancellation"
                await asyncio.sleep(0.01)
            stopped, run_id = await service.cancel_task(db, family.scope, job.id)
            await db.commit()
        assert not contender.result()
        await db.refresh(receipt.queued)
        assert run_id is None and stopped.status == "cancelled"
        assert job.cancel_requested_at is not None and not job.result_owed
        assert receipt.queued.status == "canceled"
        assert (
            await claim_next_input(db, conversation_id=job.child_conversation_id, context=ctx)
            is None
        )


async def test_time_limit_counts_execution_across_follow_up_runs(
    family: Family, record_property: Callable[[str, str], None]
) -> None:
    ctx = family.scope.context
    now = datetime.now(UTC)
    async with tenant_session(ctx, maker=family.sessions) as db:
        view, _ = await service.start_task(db, family.scope, family.target, "First", "one")
        job = view.job
        await db.commit()
        first = await db.get(ConversationRun, job.child_run_id)
        assert first is not None
        await transition_run(db, first, "running", worker_instance_id="worker-a")
        await transition_run(db, first, "completed")
        # A one-hour idle gap is outside the task's execution budget.
        job.created_at = now - timedelta(hours=2)
        previous_start = (now - timedelta(minutes=85)).replace(tzinfo=None)
        first.created_at = previous_start
        first.started_at = previous_start
        first.completed_at = previous_start + timedelta(minutes=25)
        await db.commit()
        await service.update_task(db, family.scope, job.id, "Second", "two")
        await db.commit()
        following = await claim_next_input(
            db, conversation_id=job.child_conversation_id, context=ctx
        )
        assert following is not None
        record_property("job_id", str(job.id))
        record_property("first_run_id", str(first.id))
        record_property("follow_up_run_id", str(following.run.id))
        await db.commit()
        await transition_run(db, following.run, "running", worker_instance_id="worker-b")
        await db.commit()
        await results._stop_overdue(db, job, ctx)
        await db.commit()
        assert job.timed_out_at is None
        following.run.started_at = (now - timedelta(minutes=6)).replace(tzinfo=None)
        await db.commit()
        await results._stop_overdue(db, job, ctx)
        await db.commit()
        assert job.timed_out_at is not None and following.run.cancel_requested_at is not None


@pytest.mark.parametrize("stop", ["cancel", "timeout"])
async def test_unsent_instructions_leave_the_inbox_when_the_task_stops(
    family: Family, stop: str, record_property: Callable[[str, str], None]
) -> None:
    from app.conversation_runs.inbox import list_inbox

    ctx = family.scope.context
    async with tenant_session(ctx, maker=family.sessions) as db:
        view, _ = await service.start_task(db, family.scope, family.target, "First", "one")
        job = view.job
        await db.commit()
        child = await db.get(ConversationRun, job.child_run_id)
        assert child is not None
        await transition_run(db, child, "running", worker_instance_id="worker-a")
        await db.commit()
        _, receipt, _ = await service.update_task(db, family.scope, job.id, "Second", "two")
        await db.commit()
        assert receipt.given is not None
        record_property("job_id", str(job.id))
        record_property("child_run_id", str(child.id))
        record_property("steer_id", str(receipt.given.id))
        assert [item.id for item in await list_inbox(db, child.conversation_id, ctx)] == [
            receipt.given.id
        ]
        if stop == "cancel":
            await service.cancel_task(db, family.scope, job.id)
        else:
            child.started_at = datetime.now(UTC).replace(tzinfo=None) - timedelta(minutes=31)
            await db.commit()
            await results._stop_overdue(db, job, ctx)
        await db.commit()
        await db.refresh(receipt.given)
        assert receipt.given.status == "needs_review" and receipt.given.delivery_started_at is None
        # The receipt still proves what happened to this delivery key. It is no longer
        # pending and must not present the user with something to review or resend.
        assert await list_inbox(db, child.conversation_id, ctx) == []
