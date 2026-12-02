"""A failed worker handoff must leave the input available for a fresh claim."""

import uuid
from unittest.mock import AsyncMock

import pytest
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.authz.org_context import OrgContext
from app.conversation_gate.policy import (
    LEGACY_LOCAL_DETECTOR_VERSION,
    LOCAL_DETECTOR_VERSION,
    GatePolicy,
)
from app.conversation_runs import jobs as run_jobs
from app.conversation_runs import site
from app.conversation_runs.jobs import enqueue_run
from app.guardrails.pinning import ADMISSION_METADATA_KEY
from app.jobs.context import JobContext
from app.models.conversation_run import ConversationRun
from app.models.conversation_run_input import ConversationRunInput
from app.models.job import Job
from app.services import conversation_run_queue_service
from app.services import conversation_run_queue_worker as queue_worker
from tests.authz.unit_scope_fixture import unit_context
from tests.integration.test_conversation_queue_concurrency import (
    _enqueue,
    _postgres_session_factory,
    _seed_conversation,
)

pytestmark = pytest.mark.integration


@pytest.mark.parametrize(
    ("detector", "expected_job"),
    [
        (LOCAL_DETECTOR_VERSION, site.GATED_RUN_JOB),
        (LEGACY_LOCAL_DETECTOR_VERSION, site.LEGACY_GATED_RUN_JOB),
    ],
)
async def test_worker_checks_its_job_version_against_the_run_pin(
    detector: str, expected_job: str
) -> None:
    sessions, engine = _postgres_session_factory()
    try:
        user, _, conversation = await _seed_conversation(sessions)
        input_id = await _enqueue(
            sessions, user_id=user, conversation_id=conversation, request_id="versioned-job"
        )
        scope = unit_context(user)
        async with sessions() as db:
            queued = await db.get(ConversationRunInput, input_id)
            assert queued
            policy = GatePolicy(
                tenant_id=scope.tenant_id,
                mode="enforce",
                configured_mode="enforce",
                detector_version=detector,
            )
            queued.admission_policy_snapshot = policy.to_snapshot()
            queued.admission_policy_version = policy.version
            queued.admission_inspection_status = "complete"
            queued.admission_detector_version = policy.detector_version
            claimed = await conversation_run_queue_service.claim_next_input(
                db, context=scope, conversation_id=conversation
            )
            assert claimed
            run = claimed.run
            job = await enqueue_run(db, scope, run_id=run.id, input_id=input_id)
            assert job.type == expected_job
            assert (await enqueue_run(db, scope, run_id=run.id, input_id=input_id)).id == job.id
            job.state, job.attempts, job.locked_by = "running", 1, "compatible"
            await db.commit()
            context = JobContext(
                job.id,
                scope.tenant_id,
                scope.org_id,
                user,
                job.type,
                1,
                job.payload,
                sessions,
                AsyncMock(),
            )
            assert await run_jobs._state(context, run.id, input_id)
            other_job = (
                site.LEGACY_GATED_RUN_JOB
                if expected_job == site.GATED_RUN_JOB
                else site.GATED_RUN_JOB
            )
            job.type = context.type = other_job
            await db.commit()
            assert await run_jobs._state(context, run.id, input_id) is None
            # Even a malformed legacy job cannot launch a protected run.
            job.type = site.RUN_JOB
            await db.commit()
            context.type = site.RUN_JOB
            assert await run_jobs._state(context, run.id, input_id) is None
            # Losing the run marker cannot turn this claimed protected input into a v1 job.
            run.metadata_json = {
                key: value
                for key, value in (run.metadata_json or {}).items()
                if key != ADMISSION_METADATA_KEY
            }
            await db.commit()
            assert await run_jobs._state(context, run.id, input_id) is None
            assert await run_jobs._state(context, run.id, None) is None
    finally:
        await engine.dispose()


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
