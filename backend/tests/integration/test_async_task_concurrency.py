"""Concurrent agent task calls on ordinary, independently scoped PostgreSQL connections."""

import asyncio
from collections.abc import AsyncIterator, Iterator
from dataclasses import dataclass
from uuid import UUID

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.agent_runtime.runtime_config import AsyncSubagentTarget
from app.async_tasks import results, service
from app.async_tasks.service import TaskRefused, TaskScope
from app.config import settings
from app.database import ShieldedAsyncSession, tenant_session
from app.models.agent import Agent
from app.models.independent_chat_job import IndependentChatJob
from app.models.model import Model
from tests.authz.i06_rls_lab import RlsLab, async_url, rls_lab
from tests.feature_setting_helpers import company_allows_independent_work
from tests.integration.test_independent_chat_job_idempotency import _accepted_parent

pytestmark = [pytest.mark.integration, pytest.mark.asyncio]


@dataclass
class Family:
    sessions: async_sessionmaker[ShieldedAsyncSession]
    scope: TaskScope
    target: AsyncSubagentTarget


@pytest.fixture
def lab() -> Iterator[RlsLab]:
    with rls_lab() as value:
        yield value


@pytest.fixture
async def family(lab: RlsLab, monkeypatch: pytest.MonkeyPatch) -> AsyncIterator[Family]:
    admin = create_async_engine(async_url(lab.admin_url))
    app = create_async_engine(async_url(lab.app_url))
    sessions = async_sessionmaker(app, class_=ShieldedAsyncSession, expire_on_commit=False)
    for flag in (
        "inbox_agent_sources_enabled",
        "independent_chat_jobs_enabled",
        "chat_work_notifications_enabled",
        "db_rls_enabled",
    ):
        monkeypatch.setattr(settings, flag, True)
    company_allows_independent_work(monkeypatch)
    monkeypatch.setattr(service, "async_session", sessions)
    monkeypatch.setattr(results, "async_session", sessions)
    try:
        seed = async_sessionmaker(admin, expire_on_commit=False)
        ctx, room, run, target = await _accepted_parent(seed)
        async with seed() as db:
            child = await db.get(Agent, target)
            assert child and child.model_id
            model = await db.get(Model, child.model_id)
            assert model
            model.provider = "openai_compatible"
            await db.commit()
        yield Family(
            sessions,
            TaskScope(ctx, room, run),
            AsyncSubagentTarget(str(target), "researcher", "Research"),
        )
    finally:
        await app.dispose()
        await admin.dispose()


async def test_parallel_tool_calls_share_the_conversation_task_limit(family: Family) -> None:
    barrier = asyncio.Barrier(6)

    async def start(call: str) -> UUID | None:
        async with tenant_session(family.scope.context, maker=family.sessions) as db:
            await barrier.wait()
            try:
                task, _ = await service.start_task(
                    db, family.scope, family.target, "Research", call
                )
            except TaskRefused as exc:
                assert "limit" in str(exc)
                return None
            await db.commit()
            return task.job.id

    async with asyncio.timeout(30):
        launched = await asyncio.gather(*(start(str(i)) for i in range(6)))
    async with tenant_session(family.scope.context, maker=family.sessions) as db:
        rows = list(
            await db.scalars(
                select(IndependentChatJob).where(
                    IndependentChatJob.parent_conversation_id == family.scope.conversation_id
                )
            )
        )
        assert len(rows) == 3, [str(row.id) for row in rows]
        assert {row.id for row in rows} == {ident for ident in launched if ident}
        first = rows[0]
        replay, created = await service.start_task(
            db, family.scope, family.target, "Research", str(first.tool_call_id)
        )
        assert replay.job.id == first.id and not created


async def test_child_execution_recognizes_a_run_started_by_a_parent_follow_up(
    family: Family,
) -> None:
    from app.authz.independent_job_execution import authorize_independent_job_execution
    from app.models.conversation_run import ConversationRun
    from app.services.conversation_run_queue_service import claim_next_input
    from app.services.conversation_run_state import transition_run

    ctx = family.scope.context
    async with tenant_session(ctx, maker=family.sessions) as db:
        view, _ = await service.start_task(
            db, family.scope, family.target, "First question", "first"
        )
        job = view.job
        await db.commit()
        first = await db.get(ConversationRun, job.child_run_id)
        assert first
        await transition_run(db, first, "running", worker_instance_id="worker-a")
        await transition_run(db, first, "completed")
        await db.commit()
        _, receipt, _ = await service.update_task(
            db, family.scope, job.id, "Next question", "second"
        )
        assert receipt.placement == "next_run"
        await db.commit()
        follow = await claim_next_input(db, conversation_id=job.child_conversation_id, context=ctx)
        assert follow and follow.input.id == receipt.queued.id
        await db.commit()
        assert await authorize_independent_job_execution(
            db, run_id=follow.run.id, conversation_id=job.child_conversation_id, context=ctx
        )


async def test_follow_up_waits_for_result_delivery_without_locking_the_task_first(
    family: Family,
) -> None:
    from sqlalchemy import text

    from app.models.conversation_run import ConversationRun
    from app.services.conversation_run_state import transition_run
    from app.services.conversation_run_steers import lock_steer_conversation

    ctx = family.scope.context
    async with tenant_session(ctx, maker=family.sessions) as courier:
        view, _ = await service.start_task(
            courier, family.scope, family.target, "Research", "first"
        )
        job = view.job
        await courier.commit()
        first = await courier.get(ConversationRun, job.child_run_id)
        assert first
        await transition_run(courier, first, "running", worker_instance_id="worker-a")
        await transition_run(courier, first, "failed")
        await courier.commit()

        # Pause the transaction delivering the child's terminal result after it takes the
        # parent proof, then let the other process try to give that child a follow-up.
        await lock_steer_conversation(courier, family.scope.conversation_id, ctx)
        backend_pid: asyncio.Future[int] = asyncio.get_running_loop().create_future()

        async def follow_up() -> UUID:
            async with tenant_session(ctx, maker=family.sessions) as updater:
                backend_pid.set_result(await updater.scalar(text("SELECT pg_backend_pid()")))
                _, receipt, _ = await service.update_task(
                    updater, family.scope, job.id, "Keep going", "follow-up"
                )
                await updater.commit()
                return receipt.queued.id

        async with asyncio.timeout(20), asyncio.TaskGroup() as group:
            updated = group.create_task(follow_up())
            pid = await backend_pid
            while not await courier.scalar(  # noqa: ASYNC110 - observe the database lock wait
                text("SELECT pg_backend_pid() = ANY(pg_blocking_pids(:pid))"), {"pid": pid}
            ):
                await asyncio.sleep(0.02)
            delivered = await results.deliver_result(courier, job, ctx)
            assert delivered and delivered.created
            await courier.commit()
        assert updated.result() != delivered.queued.id
        await courier.refresh(job)
        assert job.result_owed and job.result_delivered_run_id == first.id


async def test_cancel_parent_with_children_while_a_completed_child_delivers(family: Family) -> None:
    from fastapi import Request
    from sqlalchemy import text

    from app.dependencies import CurrentUser
    from app.models.conversation import Conversation
    from app.models.conversation_run import ConversationRun
    from app.routers.conversation_run_cancel import cancel_owned_conversation_run
    from app.services.agent_execution_acceptance import (
        OwnedExecutionRequest,
        accept_owned_execution,
    )
    from app.services.conversation_run_state import transition_run
    from app.services.conversation_run_steers import lock_steer_conversation

    ctx = family.scope.context
    async with tenant_session(ctx, maker=family.sessions) as courier:
        room = await courier.get(Conversation, family.scope.conversation_id)
        assert room and room.agent_id
        accepted = await accept_owned_execution(
            courier,
            OwnedExecutionRequest(
                conversation_id=room.id,
                root_agent_id=room.agent_id,
                context=ctx,
                source="chat",
                input_preview="Research",
            ),
        )
        parent = await courier.get(ConversationRun, accepted.run_id)
        assert parent
        await transition_run(courier, parent, "running", worker_instance_id="parent-worker")
        await courier.commit()
        scope = TaskScope(ctx, room.id, parent.id)
        finished, _ = await service.start_task(courier, scope, family.target, "Research A", "one")
        await courier.commit()
        remaining, _ = await service.start_task(courier, scope, family.target, "Research B", "two")
        await courier.commit()
        first = await courier.get(ConversationRun, finished.job.child_run_id)
        assert first
        await transition_run(courier, first, "running", worker_instance_id="worker-a")
        await transition_run(courier, first, "failed")
        await courier.commit()

        await lock_steer_conversation(courier, room.id, ctx)
        backend_pid: asyncio.Future[int] = asyncio.get_running_loop().create_future()

        async def stop_parent() -> str:
            async with tenant_session(ctx, maker=family.sessions) as other:
                backend_pid.set_result(
                    (await other.execute(text("SELECT pg_backend_pid()"))).scalar_one()
                )
                result = await cancel_owned_conversation_run(
                    db=other,
                    conversation_id=room.id,
                    run_id=parent.id,
                    user=CurrentUser(id=ctx.user_id, email="owner@example.test", name="Owner"),
                    context=ctx,
                    request=Request({"type": "http", "headers": []}),
                    cancel_independent_jobs=True,
                )
                return result.run.status

        async with asyncio.timeout(20), asyncio.TaskGroup() as group:
            cancel = group.create_task(stop_parent())
            pid = await backend_pid
            while not await courier.scalar(  # noqa: ASYNC110 - observe the database lock wait
                text("SELECT pg_backend_pid() = ANY(pg_blocking_pids(:pid))"), {"pid": pid}
            ):
                assert not cancel.done()
                await asyncio.sleep(0.02)
            receipt = await results.deliver_result(courier, finished.job, ctx)
            assert receipt and receipt.created
            await courier.commit()
        assert cancel.result() == "canceling"
        await courier.refresh(remaining.job)
        assert remaining.job.cancel_requested_at is not None
        await courier.refresh(finished.job)
        assert finished.job.result_delivered_run_id == first.id and not finished.job.result_owed


async def test_a_follow_up_waits_for_a_task_slot_before_restarting(family: Family) -> None:
    from app.models.conversation_run import ConversationRun
    from app.services.conversation_run_queue_service import claim_next_input
    from app.services.conversation_run_state import transition_run

    ctx = family.scope.context
    async with tenant_session(ctx, maker=family.sessions) as db:
        task, _ = await service.start_task(db, family.scope, family.target, "Earlier", "old")
        await db.commit()
        first = await db.get(ConversationRun, task.job.child_run_id)
        assert first
        await transition_run(db, first, "running", worker_instance_id="worker-a")
        await transition_run(db, first, "completed")
        await db.commit()
        for number in range(3):
            busy, _ = await service.start_task(
                db, family.scope, family.target, "Independent work", f"busy-{number}"
            )
            await db.commit()
        _, receipt, _ = await service.update_task(
            db, family.scope, task.job.id, "Also check", "more"
        )
        await db.commit()
        child_id = task.job.child_conversation_id
        assert await claim_next_input(db, conversation_id=child_id, context=ctx) is None
        await db.commit()
        await db.refresh(receipt.queued)
        assert receipt.queued.status == "pending"
        finished = await db.get(ConversationRun, busy.job.child_run_id)
        assert finished
        await transition_run(db, finished, "running", worker_instance_id="worker-b")
        await transition_run(db, finished, "completed")
        await db.commit()
        picked = await claim_next_input(db, conversation_id=child_id, context=ctx)
        assert picked and picked.input.id == receipt.queued.id
