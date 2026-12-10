"""Settle a backlog of child results under tenant RLS with concurrent couriers."""

import asyncio
from collections.abc import Callable
from uuid import uuid4

import pytest
from langgraph.checkpoint.postgres.aio import AsyncPostgresSaver
from sqlalchemy import select

from app.agent_runtime import checkpointer
from app.async_tasks import results, service
from app.database import tenant_session
from app.models.conversation_run import ConversationRun
from app.models.conversation_run_input import ConversationRunInput
from app.models.independent_chat_job import IndependentChatJob
from app.services.conversation_run_queue_service import claim_next_input
from app.services.conversation_run_state import transition_run
from tests.authz.i06_rls_lab import RlsLab
from tests.integration.test_async_task_concurrency import Family
from tests.integration.test_async_task_concurrency import family as family
from tests.integration.test_async_task_concurrency import lab as lab
from tests.integration.test_conversation_message_replies import _save_answer

pytestmark = [pytest.mark.integration, pytest.mark.asyncio]


@pytest.mark.parametrize("follow_running", [False, True])
async def test_concurrent_couriers_deliver_each_run_in_order(
    follow_running: bool,
    family: Family,
    lab: RlsLab,
    record_property: Callable[[str, object], None],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    ctx = family.scope.context
    async with tenant_session(ctx, maker=family.sessions) as db:
        task, _ = await service.start_task(db, family.scope, family.target, "First question", "q1")
        job = task.job
        await db.commit()
        first = await db.get(ConversationRun, job.child_run_id)
        assert first is not None
        await transition_run(db, first, "running", worker_instance_id="one")
        await transition_run(db, first, "completed")
        await db.commit()
        await service.update_task(db, family.scope, job.id, "Next question", "q2")
        await db.commit()
        follow = await claim_next_input(db, conversation_id=job.child_conversation_id, context=ctx)
        assert follow is not None
        await transition_run(db, follow.run, "running", worker_instance_id="two")
        if not follow_running:
            await transition_run(db, follow.run, "completed")
        await db.commit()
        runs = (first.id, follow.run.id)
        job_id = job.id

    barrier = asyncio.Barrier(4)

    async def settle() -> None:
        async with tenant_session(ctx, maker=family.sessions) as db:
            job = await db.get(IndependentChatJob, job_id)
            assert job is not None
            await barrier.wait()
            await results.deliver_result(db, job, ctx)
            await db.commit()

    conninfo = lab.admin_url.set(drivername="postgresql").render_as_string(hide_password=False)
    async with AsyncPostgresSaver.from_conn_string(conninfo) as saver:
        await saver.setup()
        monkeypatch.setattr(checkpointer, "get_checkpointer", lambda: saver)
        for run_id in runs:
            await _save_answer(
                saver, job.child_conversation_id, run_id, ctx.tenant_id, f"answer for {run_id}"
            )
        await _save_answer(
            saver, job.child_conversation_id, uuid4(), ctx.tenant_id, "unrelated conversation tip"
        )
        async with asyncio.timeout(30):
            await asyncio.gather(*(settle() for _ in range(4)))
            if follow_running:
                async with tenant_session(ctx, maker=family.sessions) as db:
                    open_job = await db.get(IndependentChatJob, job_id)
                    assert open_job and open_job.result_owed
                    assert open_job.result_delivered_run_id == runs[0]
                    active = await db.get(ConversationRun, runs[1])
                    assert active and active.is_active
                    await transition_run(db, active, "completed")
                    await db.commit()
                await asyncio.gather(*(settle() for _ in range(4)))
    async with tenant_session(ctx, maker=family.sessions) as db:
        rows = list(
            await db.scalars(
                select(ConversationRunInput)
                .where(
                    ConversationRunInput.sender_task_id == job_id,
                    ConversationRunInput.source == "subagent_result",
                )
                .order_by(ConversationRunInput.created_at)
            )
        )
        assert [row.sender_run_id for row in rows] == list(runs)
        for index, row in enumerate(rows):
            text = str(row.input_payload)
            assert "unrelated conversation tip" not in text
            assert f"answer for {runs[index]}" in text
            assert ("from an earlier run" in text) == (index == 0)
        job = await db.get(IndependentChatJob, job_id)
        assert job is not None and not job.result_owed and job.result_delivered_run_id == runs[1]
        _, replay, _ = await service.update_task(db, family.scope, job_id, "Next question", "q2")
        assert not replay.created and not job.result_owed
        record_property("job", str(job_id))
        record_property("child_runs", ",".join(str(run_id) for run_id in runs))
        record_property("parent_inputs", ",".join(str(row.id) for row in rows))


async def test_recovery_skips_only_initial_runs_still_inside_their_budget(
    family: Family, monkeypatch: pytest.MonkeyPatch
) -> None:
    from datetime import UTC, datetime, timedelta
    from unittest.mock import AsyncMock

    ctx = family.scope.context
    async with tenant_session(ctx, maker=family.sessions) as db:
        fresh, _ = await service.start_task(db, family.scope, family.target, "Fresh", "fresh")
        await db.commit()
        expired, _ = await service.start_task(db, family.scope, family.target, "Expired", "expired")
        await db.commit()
        old_run = await db.get(ConversationRun, expired.job.child_run_id)
        assert old_run
        await transition_run(db, old_run, "running", worker_instance_id="slow-worker")
        old_run.started_at = datetime.now(UTC).replace(tzinfo=None) - timedelta(hours=3)
        await db.commit()

    monkeypatch.setattr(results, "_scan_after", None)
    recovered = AsyncMock(wraps=results._recover_job)
    monkeypatch.setattr(results, "_recover_job", recovered)
    await results.recover_task_results()
    recovered.assert_awaited_once_with(expired.job.id, ctx)
    async with tenant_session(ctx, maker=family.sessions) as db:
        overdue = await db.get(IndependentChatJob, expired.job.id)
        fresh_run = await db.get(ConversationRun, fresh.job.child_run_id)
        assert overdue and overdue.timed_out_at
        assert fresh_run and fresh_run.status == "queued"
        await transition_run(db, fresh_run, "running", worker_instance_id="fast-worker")
        await transition_run(db, fresh_run, "failed")
        await db.commit()

    pending = AsyncMock()
    monkeypatch.setattr(results, "_recover_job", pending)
    await results.recover_task_results()
    assert {call.args[0] for call in pending.await_args_list} == {fresh.job.id, expired.job.id}
