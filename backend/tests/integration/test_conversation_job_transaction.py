"""A failed worker handoff must leave the input available for a fresh claim."""

import uuid
from unittest.mock import AsyncMock

import pytest
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.authz.org_context import OrgContext
from app.conversation_runs.jobs import enqueue_run
from app.models.conversation_run import ConversationRun
from app.models.conversation_run_input import ConversationRunInput
from app.models.job import Job
from app.services import conversation_run_queue_worker as queue_worker
from tests.integration.test_conversation_queue_concurrency import (
    _enqueue,
    _postgres_session_factory,
    _seed_conversation,
)

pytestmark = pytest.mark.integration


async def test_aborted_dispatch_rolls_back_the_run_claim_and_flushed_job(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    sessions, engine = _postgres_session_factory()
    try:
        user, _, conversation = await _seed_conversation(sessions)
        item = await _enqueue(
            sessions, user_id=user, conversation_id=conversation, request_id="worker-rollback"
        )
        monkeypatch.setattr(queue_worker, "async_session", sessions)
        monkeypatch.setattr(queue_worker, "runs_on_worker", AsyncMock(return_value=True))
        attempted: list[uuid.UUID] = []

        async def fail_after_job_savepoint(
            db: AsyncSession, context: OrgContext, *, run_id: uuid.UUID, input_id: uuid.UUID
        ) -> Job:
            await enqueue_run(db, context, run_id=run_id, input_id=input_id)
            attempted.append(run_id)
            raise RuntimeError("abort after job flush")

        with monkeypatch.context() as patch:
            patch.setattr(queue_worker, "enqueue_run", fail_after_job_savepoint)
            with pytest.raises(RuntimeError, match="abort after job flush"):
                await queue_worker.dispatch_next_for_conversation(conversation)

        async with sessions() as db:
            queued = await db.get(ConversationRunInput, item)
            assert queued is not None and queued.status == "pending" and queued.run_id is None
            assert await db.get(ConversationRun, attempted[0]) is None
            assert (
                await db.scalar(
                    select(func.count())
                    .select_from(Job)
                    .where(Job.resource_id == str(attempted[0]))
                )
                == 0
            )

        claimed = await queue_worker.dispatch_next_for_conversation(conversation)
        assert claimed is not None and claimed.id == item
        async with sessions() as db:
            job = await db.scalar(select(Job).where(Job.resource_id == str(claimed.run_id)))
            assert job is not None and job.state == "queued"
            assert job.payload == {"run_id": str(claimed.run_id), "input_id": str(item)}
            assert (
                await db.scalar(
                    select(func.count())
                    .select_from(ConversationRun)
                    .where(ConversationRun.conversation_id == conversation)
                )
                == 1
            )
    finally:
        await engine.dispose()
