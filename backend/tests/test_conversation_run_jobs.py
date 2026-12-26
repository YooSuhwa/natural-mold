"""A chat run handed to the workers: accepted by the API, executed by a job worker."""

from __future__ import annotations

import asyncio
import uuid
from collections.abc import AsyncGenerator, Iterator
from datetime import timedelta
from typing import Any, Literal
from unittest.mock import AsyncMock

import pytest
from httpx import AsyncClient, Response
from langgraph.checkpoint.memory import InMemorySaver
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import _settings_from_env_file, settings
from app.conversation_gate.decisions import GateReason, GateRejected
from app.conversation_gate.policy import GatePolicy
from app.conversation_runs import site
from app.conversation_runs.jobs import enqueue_run
from app.conversation_runs.site import RUN_JOB
from app.conversation_runs.status import conversation_status
from app.guardrails.pinning import ADMISSION_METADATA_KEY
from app.jobs import registry, service
from app.jobs.worker import Worker
from app.models.ag_ui_command_receipt import AgUiCommandReceipt
from app.models.conversation_run import ConversationRun
from app.models.conversation_run_input import ConversationRunInput
from app.models.job import Job, JobWorker
from app.services import ag_ui_deferred_delivery as delivery
from app.services import (
    conversation_run_queue_service,
    conversation_run_queue_worker,
    conversation_run_service,
    conversation_run_worker,
)
from tests.ag_ui_deferred_testkit import seed_deferred
from tests.authz.g03_support import ag_ui_run_input
from tests.authz.org_context_fixture import org_fixture as org_fixture
from tests.authz.private_scope_fixture import PrivateScopes
from tests.authz.private_scope_fixture import private_scopes as private_scopes
from tests.authz.unit_scope_fixture import unit_context
from tests.conftest import TEST_USER_ID, TestSession
from tests.integration._seed import seed_conversation_with_agent
from tests.test_ag_ui_command_http import detached_reader as detached_reader

OWNER = unit_context(TEST_USER_ID)


@pytest.fixture(autouse=True)
def _isolated() -> Iterator[None]:
    saved = dict(registry._TYPES)
    site.forget_workers()
    conversation_run_worker.reset_run_task_registry_for_tests(
        conversation_run_worker.RunTaskRegistry(worker_instance_id="this-process")
    )
    yield
    site.serve_runs(False)
    registry._TYPES.clear()
    registry._TYPES.update(saved)


def _run_worker(name: str = "runs-1") -> Worker:
    return Worker(worker_id=name, concurrency=2, maker=TestSession, types=(RUN_JOB,))


async def _alive(worker: Worker) -> None:
    await worker._beat_worker()
    site.forget_workers()


async def _queued(db: AsyncSession, text: str = "요약해줘") -> tuple[uuid.UUID, uuid.UUID]:
    conversation_id = await seed_conversation_with_agent()
    queued = await conversation_run_queue_service.enqueue_input(
        db,
        conversation_id=conversation_id,
        context=OWNER,
        client_request_id=str(uuid.uuid4()),
        source="chat",
        input_payload={"messages": [{"role": "user", "content": text}]},
        attachment_ids=[],
        checkpoint_id=None,
        priority=0,
    )
    await db.commit()
    return conversation_id, queued.id


def _executor(seen: list[Any], monkeypatch: pytest.MonkeyPatch) -> None:
    async def executor(_cfg: Any, payload: Any, **_: Any) -> AsyncGenerator[str, None]:
        seen.append(payload)
        if False:
            yield ""

    monkeypatch.setattr(conversation_run_queue_worker, "execute_agent_stream_langgraph", executor)


async def _jobs() -> list[Job]:
    async with TestSession() as db:
        return list(await db.scalars(select(Job).where(Job.type == RUN_JOB)))


async def test_runs_stay_in_the_accepting_process_with_the_api_override(
    db: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    seen: list[Any] = []
    _executor(seen, monkeypatch)
    monkeypatch.setattr(settings, "chat_run_execution", "api")
    await _alive(_run_worker())
    conversation_id, _ = await _queued(db)

    await conversation_run_queue_worker.dispatch_next_for_conversation(conversation_id)
    tasks = conversation_run_worker.get_run_task_registry()
    [run_id] = tasks.active_run_ids()
    task = tasks.get(run_id)
    assert task is not None
    await task

    assert await _jobs() == []
    assert len(seen) == 1


async def test_the_switch_does_nothing_without_a_live_run_worker(
    db: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(settings, "chat_run_execution", "worker")
    sessions = conversation_run_queue_worker._session_factory()
    assert await site.runs_on_worker(sessions) is False

    other = Worker(worker_id="other", maker=TestSession)
    assert RUN_JOB not in other.types
    await _alive(other)
    assert await site.runs_on_worker(sessions) is False
    gone = _run_worker("gone")
    await _alive(gone)
    row = await db.get(JobWorker, "gone")
    assert row is not None
    row.heartbeat_at = service.now() - timedelta(minutes=5)
    await db.commit()
    site.forget_workers()
    assert await site.runs_on_worker(sessions) is False

    await _alive(_run_worker("alive"))
    assert await site.runs_on_worker(sessions) is True


@pytest.mark.parametrize(
    "old_types",
    [
        (site.RUN_JOB,),
        (site.RUN_JOB, site.LEGACY_GATED_RUN_JOB),
        (site.LEGACY_GATED_RUN_JOB,),
        (site.RUN_JOB, site.LEGACY_GATED_RUN_JOB, site.PREVIOUS_GATED_RUN_JOB),
    ],
)
async def test_gate_admission_checks_every_live_chat_worker_without_caching(
    db: AsyncSession,
    old_types: tuple[str, ...],
) -> None:
    sessions = conversation_run_queue_worker._session_factory()
    await site.require_gate_capable_workers(sessions)
    await Worker(worker_id="general", maker=TestSession)._beat_worker()
    await Worker(worker_id="new", maker=TestSession, types=site.CHAT_JOBS)._beat_worker()
    await site.require_gate_capable_workers(sessions)

    await Worker(worker_id="old", maker=TestSession, types=old_types)._beat_worker()
    with pytest.raises(GateRejected) as refused:
        await site.require_gate_capable_workers(sessions)
    assert refused.value.reason == GateReason.WORKER_INCOMPATIBLE
    assert refused.value.status == 503
    gone = await db.get(JobWorker, "old")
    assert gone
    gone.heartbeat_at = service.now() - timedelta(minutes=1)
    await db.commit()
    await site.require_gate_capable_workers(sessions)


async def _protected_input(db: AsyncSession) -> tuple[uuid.UUID, uuid.UUID]:
    conversation_id, input_id = await _queued(db)
    row = await db.get(ConversationRunInput, input_id)
    assert row
    policy = GatePolicy(tenant_id=OWNER.tenant_id, mode="enforce", configured_mode="enforce")
    row.admission_policy_snapshot = dict(policy.to_snapshot())
    row.admission_policy_version = policy.version
    row.admission_inspection_status = "complete"
    row.admission_detector_version = policy.detector_version
    await db.commit()
    return conversation_id, input_id


@pytest.mark.parametrize("altered", ["removed", "other_version", "off"])
async def test_job_issuance_rejects_an_input_and_run_with_different_pins(
    db: AsyncSession, altered: str
) -> None:
    conversation_id, input_id = await _protected_input(db)
    claimed = await conversation_run_queue_service.claim_next_input(
        db, conversation_id=conversation_id, context=OWNER
    )
    assert claimed and claimed.run.metadata_json
    run = claimed.run
    metadata = dict(run.metadata_json or {})
    if altered == "removed":
        del metadata[ADMISSION_METADATA_KEY]
    else:
        changed = GatePolicy(
            tenant_id=OWNER.tenant_id,
            mode="off" if altered == "off" else "enforce",
            configured_mode="enforce",
            action="block",
        )
        metadata[ADMISSION_METADATA_KEY] = changed.to_snapshot()
    run.metadata_json = metadata
    with pytest.raises(GateRejected) as error:
        await enqueue_run(db, OWNER, run_id=run.id, input_id=input_id)
    assert error.value.reason == GateReason.INVALID_ADMISSION
    assert await db.scalar(select(Job.id).where(Job.resource_id == str(run.id))) is None


async def test_off_input_uses_the_legacy_job_only_when_the_run_has_no_gate_marker(
    db: AsyncSession,
) -> None:
    conversation_id, input_id = await _queued(db)
    queued = await db.get(ConversationRunInput, input_id)
    assert queued
    off = GatePolicy(tenant_id=OWNER.tenant_id, mode="off")
    queued.admission_policy_snapshot = dict(off.to_snapshot())
    queued.admission_policy_version = off.version
    queued.admission_inspection_status = "not_required"
    claimed = await conversation_run_queue_service.claim_next_input(
        db, conversation_id=conversation_id, context=OWNER
    )
    assert claimed
    run = claimed.run
    job = await enqueue_run(db, OWNER, run_id=run.id, input_id=input_id)
    assert job.type == site.RUN_JOB
    run.metadata_json = {**(run.metadata_json or {}), ADMISSION_METADATA_KEY: None}
    with pytest.raises(GateRejected):
        await enqueue_run(db, OWNER, run_id=run.id, input_id=input_id)


async def test_protected_job_waits_for_a_compatible_worker_on_rollback(
    db: AsyncSession,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    conversation_id, input_id = await _protected_input(db)
    claimed = await conversation_run_queue_service.claim_next_input(
        db, conversation_id=conversation_id, context=OWNER
    )
    assert claimed
    run = claimed.run
    job = await enqueue_run(db, OWNER, run_id=run.id, input_id=input_id)
    retried = await enqueue_run(db, OWNER, run_id=run.id, input_id=input_id)
    assert retried.id == job.id and job.type == site.GATED_RUN_JOB
    await db.commit()

    monkeypatch.setattr(settings, "chat_run_execution", "api")
    assert await _run_worker().run_once() == 0
    assert await conversation_run_queue_worker.recover_conversation_queue() == 0
    assert not conversation_run_worker.get_run_task_registry().active_run_ids()
    claim = await service.claim(db, worker_id="upgraded", types=site.CHAT_JOBS, lease={})
    assert claim and claim.job_id == job.id and claim.type == site.GATED_RUN_JOB


async def test_old_worker_arriving_after_protected_admission_cannot_receive_the_run(
    db: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    conversation_id, input_id = await _protected_input(db)
    monkeypatch.setattr(settings, "chat_run_execution", "worker")
    launch = AsyncMock()
    monkeypatch.setattr(conversation_run_queue_worker, "launch_claimed_input", launch)
    await _alive(_run_worker("legacy"))

    claimed = await conversation_run_queue_worker.dispatch_next_for_conversation(conversation_id)

    assert claimed and claimed.id == input_id
    launch.assert_awaited_once_with(input_id)
    assert await db.scalar(select(Job.id).where(Job.resource_id == str(claimed.run_id))) is None


async def test_a_handed_run_is_started_and_finished_by_the_worker_only(
    db: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("CHAT_RUN_EXECUTION", raising=False)
    default = _settings_from_env_file(None).chat_run_execution
    assert default == "worker"
    monkeypatch.setattr(settings, "chat_run_execution", default)
    seen: list[Any] = []
    _executor(seen, monkeypatch)
    worker = _run_worker()
    await _alive(worker)
    conversation_id, input_id = await _queued(db)

    claimed = await conversation_run_queue_worker.dispatch_next_for_conversation(conversation_id)

    assert claimed is not None and claimed.id == input_id
    tasks = conversation_run_worker.get_run_task_registry()
    assert tasks.active_run_ids() == set() and seen == []
    [job] = await _jobs()
    run = await db.scalar(
        select(ConversationRun).where(ConversationRun.conversation_id == conversation_id)
    )
    assert run is not None and run.status == "queued"
    assert job.payload == {"run_id": str(run.id), "input_id": str(input_id)}
    assert (job.state, job.idempotency_key, job.actor_id) == ("queued", str(run.id), TEST_USER_ID)
    assert await conversation_status(db, conversation_id, OWNER) == "busy"
    assert await conversation_run_queue_worker.recover_conversation_queue() == 0
    assert tasks.active_run_ids() == set() and seen == []

    await worker.run_once()
    await worker.drain()

    [job] = await _jobs()
    assert (job.state, job.result) == ("succeeded", {"status": "completed"})
    await db.refresh(run)
    assert run.status == "completed" and len(seen) == 1
    assert seen[0]["messages"][-1]["content"] == "요약해줘"
    assert await conversation_status(db, conversation_id, OWNER) == "idle"


async def test_the_next_queued_message_of_a_worker_run_is_a_worker_job_too(
    db: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(settings, "chat_run_execution", "worker")
    seen: list[Any] = []
    _executor(seen, monkeypatch)
    worker = _run_worker()
    await _alive(worker)
    conversation_id, _ = await _queued(db, "첫 번째")
    await conversation_run_queue_service.enqueue_input(
        db,
        conversation_id=conversation_id,
        context=OWNER,
        client_request_id="second",
        source="chat",
        input_payload={"messages": [{"role": "user", "content": "두 번째"}]},
        attachment_ids=[],
        checkpoint_id=None,
        priority=0,
    )
    await db.commit()
    await conversation_run_queue_worker.dispatch_next_for_conversation(conversation_id)

    async with asyncio.timeout(60):
        while len(seen) < 2:
            await worker.run_once()
            await worker.drain()

    jobs = await _jobs()
    assert sorted(job.state for job in jobs) == ["succeeded", "succeeded"]
    assert [payload["messages"][-1]["content"] for payload in seen] == ["첫 번째", "두 번째"]
    inputs = list(
        await db.scalars(
            select(ConversationRunInput).where(
                ConversationRunInput.conversation_id == conversation_id
            )
        )
    )
    assert {item.run_id for item in inputs} == {uuid.UUID(job.payload["run_id"]) for job in jobs}


async def test_a_second_worker_finishes_the_job_of_a_run_that_already_ended(
    db: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(settings, "chat_run_execution", "worker")
    seen: list[Any] = []
    _executor(seen, monkeypatch)
    await _alive(_run_worker("first"))
    conversation_id, _ = await _queued(db)
    await conversation_run_queue_worker.dispatch_next_for_conversation(conversation_id)
    [job] = await _jobs()
    run = await db.get(ConversationRun, uuid.UUID(job.payload["run_id"]))
    assert run is not None
    await conversation_run_service.transition_run(db, run, "running", worker_instance_id="first")
    await conversation_run_service.transition_run(db, run, "completed")
    await db.commit()

    second = _run_worker("second")
    await second.run_once()
    await second.drain()

    [job] = await _jobs()
    assert (job.state, job.result) == ("succeeded", {"status": "completed"})
    assert seen == []


async def test_a_worker_takes_only_the_job_types_it_was_started_for(db: AsyncSession) -> None:
    default = Worker(worker_id="default", maker=TestSession)
    runs = _run_worker()

    assert RUN_JOB not in default.types and "workflow.run" in default.types
    assert runs.types == (RUN_JOB,)
    with pytest.raises(ValueError, match="unknown job types"):
        Worker(worker_id="typo", maker=TestSession, types=("conversation.runs",))


async def test_status_tells_waiting_and_failed_conversations_apart(db: AsyncSession) -> None:
    conversation_id = await seed_conversation_with_agent()
    assert await conversation_status(db, conversation_id, OWNER) == "idle"

    async def run_to(*statuses: str, **options: Any) -> ConversationRun:
        from app.authz.conversation_scope import require_conversation_agent_id
        from app.models.conversation import Conversation

        conversation = await db.get(Conversation, conversation_id)
        assert conversation is not None
        run = await conversation_run_service.create_run(
            db,
            conversation_id=conversation_id,
            agent_id=require_conversation_agent_id(conversation),
            context=OWNER,
            source="chat",
            input_preview="x",
        )
        for status in statuses:
            await conversation_run_service.transition_run(db, run, status, **options)  # type: ignore[arg-type]
        await db.commit()
        return run

    await run_to("running", "failed")
    assert await conversation_status(db, conversation_id, OWNER) == "error"
    stopped = await run_to("running")
    assert await conversation_status(db, conversation_id, OWNER) == "busy"
    await conversation_run_service.transition_run(db, stopped, "interrupted", interrupt_id="A")
    await db.commit()
    assert await conversation_status(db, conversation_id, OWNER) == "interrupted"
    await run_to("running", "completed")
    assert await conversation_status(db, conversation_id, OWNER) == "idle"


@pytest.fixture
def saver(monkeypatch: pytest.MonkeyPatch) -> InMemorySaver:
    memory = InMemorySaver()
    monkeypatch.setattr("app.agent_runtime.checkpointer._checkpointer", memory)
    monkeypatch.setattr(conversation_run_queue_worker, "async_session", TestSession)
    monkeypatch.setattr(conversation_run_worker, "async_session", TestSession)
    monkeypatch.setattr(settings, "e2e_scripted_model_enabled", True)
    return memory


async def test_web_continuation_requires_a_matching_sealed_admission(
    db: AsyncSession, saver: InMemorySaver, private_scopes: PrivateScopes
) -> None:
    case = await seed_deferred(db, private_scopes.first, saver=saver)
    run = await db.get(ConversationRun, case.run_id)
    assert run is not None
    pin = GatePolicy(case.context.tenant_id, "enforce", surface="web_chat")
    run.metadata_json = {**(run.metadata_json or {}), ADMISSION_METADATA_KEY: pin.to_snapshot()}
    await db.commit()
    with pytest.raises(delivery.InvalidDelivery):
        await delivery._prepare(db, case.run_id)
    case.receipt.delivery_encrypted = None
    await db.flush()
    with pytest.raises(GateRejected) as error:
        await enqueue_run(db, case.context, run_id=case.run_id)
    assert error.value.reason == GateReason.INVALID_ADMISSION


async def test_an_accepted_resume_or_edit_is_handed_to_the_worker_once(
    db: AsyncSession,
    saver: InMemorySaver,
    private_scopes: PrivateScopes,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(settings, "chat_run_execution", "worker")
    worker = _run_worker()
    await _alive(worker)
    scope = private_scopes.first
    case = await seed_deferred(db, scope, saver=saver)
    await enqueue_run(db, scope, run_id=case.run_id)
    await db.commit()
    started: list[uuid.UUID] = []

    async def start(**launch: Any) -> None:
        started.append(launch["run_id"])
        async with TestSession() as session:
            run = await session.get(ConversationRun, launch["run_id"])
            assert run is not None
            await conversation_run_service.transition_run(
                session, run, "running", worker_instance_id="runs-1"
            )
            await conversation_run_service.transition_run(session, run, "completed")
            await session.commit()

    monkeypatch.setattr(conversation_run_queue_worker, "start_conversation_run", start)

    assert await delivery.dispatch_ag_ui_run(case.run_id) is None

    assert started == []
    [job] = await _jobs()
    assert job.payload == {"run_id": str(case.run_id)}
    assert (job.tenant_id, job.org_id, job.actor_id) == (
        scope.tenant_id,
        scope.org_id,
        scope.user_id,
    )
    await delivery.recover_ag_ui_deliveries()
    assert len(await _jobs()) == 1 and started == []

    await worker.run_once()
    await worker.drain()

    [job] = await _jobs()
    assert (job.state, job.result) == ("succeeded", {"status": "completed"})
    assert started == [case.run_id]


async def test_the_stale_sweep_leaves_a_worker_run_to_the_worker_that_claims_its_job(
    db: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    from app.services import conversation_run_recovery as recovery

    monkeypatch.setattr(settings, "chat_run_execution", "worker")
    await _alive(_run_worker())
    conversation_id, _ = await _queued(db)
    await conversation_run_queue_worker.dispatch_next_for_conversation(conversation_id)
    [job] = await _jobs()
    run = await db.get(ConversationRun, uuid.UUID(job.payload["run_id"]))
    assert run is not None
    await conversation_run_service.transition_run(db, run, "running", worker_instance_id="dead")
    run.owner_generation, run.owner_token = 1, uuid.uuid4()
    run.heartbeat_at = service.now().replace(tzinfo=None) - timedelta(hours=1)
    await db.commit()
    taken: list[uuid.UUID] = []

    async def take(row: Any, **_: Any) -> bool:
        taken.append(row.id)
        return True

    monkeypatch.setattr(recovery, "_recover", take)
    stale_before = service.now().replace(tzinfo=None)

    async def sweep(**only: Any) -> int:
        return await recovery.recover_stale_chat_runs(
            session_factory=TestSession, stale_before=stale_before, **only
        )

    assert await sweep() == 0 and taken == []
    assert await sweep(run_id=uuid.uuid4()) == 0 and taken == []
    assert await sweep(run_id=run.id) == 1 and taken == [run.id]
    async with TestSession() as session:
        held = await session.get(Job, job.id)
        assert held is not None
        held.state = "failed"
        await session.commit()
    assert await sweep() == 1 and taken == [run.id, run.id]


async def test_an_accepted_run_whose_job_gave_up_is_started_by_the_api_again(
    db: AsyncSession,
    saver: InMemorySaver,
    private_scopes: PrivateScopes,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(settings, "chat_run_execution", "worker")
    await _alive(_run_worker())
    case = await seed_deferred(db, private_scopes.first, saver=saver)
    await enqueue_run(db, case.context, run_id=case.run_id)
    await db.commit()
    start = AsyncMock()
    monkeypatch.setattr(conversation_run_queue_worker, "start_conversation_run", start)
    await delivery.dispatch_ag_ui_run(case.run_id)
    [job] = await _jobs()
    async with TestSession() as session:
        held = await session.get(Job, job.id)
        assert held is not None
        held.state = "failed"
        await session.commit()
    start.assert_not_awaited()

    await delivery.dispatch_ag_ui_run(case.run_id)

    start.assert_awaited_once()
    assert len(await _jobs()) == 1


async def _handed(db: AsyncSession, monkeypatch: pytest.MonkeyPatch) -> tuple[ConversationRun, Job]:
    """A queued message accepted in worker mode: its run and job exist, nothing started."""
    monkeypatch.setattr(settings, "chat_run_execution", "worker")
    await _alive(_run_worker("first"))
    conversation_id, _ = await _queued(db)
    await conversation_run_queue_worker.dispatch_next_for_conversation(conversation_id)
    [job] = await _jobs()
    run = await db.get(ConversationRun, uuid.UUID(job.payload["run_id"]))
    assert run is not None and run.status == "queued"
    return run, job


async def _no_run_worker(db: AsyncSession) -> None:
    for row in await db.scalars(select(JobWorker)):
        await db.delete(row)
    await db.commit()
    site.forget_workers()


async def test_a_run_waiting_for_a_worker_slot_is_not_swept_as_stale(
    db: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    run, _ = await _handed(db, monkeypatch)
    run.created_at = run.created_at - timedelta(hours=1)
    await db.commit()

    await conversation_run_service.sweep_stale_conversation_runs(session_factory=TestSession)

    await db.refresh(run)
    assert run.status == "queued" and run.is_active
    await _no_run_worker(db)
    await conversation_run_service.sweep_stale_conversation_runs(session_factory=TestSession)
    await db.refresh(run)
    assert run.status == "queued"


async def test_the_api_starts_a_handed_run_itself_once_no_run_worker_is_left(
    db: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    seen: list[Any] = []
    _executor(seen, monkeypatch)
    run, job = await _handed(db, monkeypatch)
    assert await conversation_run_queue_worker.recover_conversation_queue() == 0
    await _no_run_worker(db)
    monkeypatch.setattr(settings, "chat_run_execution", "api")

    assert await conversation_run_queue_worker.recover_conversation_queue() == 1
    tasks = conversation_run_worker.get_run_task_registry()
    task = tasks.get(run.id)
    assert task is not None
    await task

    await db.refresh(run)
    assert run.status == "completed" and len(seen) == 1
    worker = _run_worker("late")
    await worker.run_once()
    await worker.drain()
    [job] = await _jobs()
    assert (job.state, job.result) == ("succeeded", {"status": "completed"})
    assert len(seen) == 1


async def test_a_leased_job_keeps_its_run_with_the_worker_that_holds_it(
    db: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    run, job = await _handed(db, monkeypatch)
    async with TestSession() as session:
        held = await session.get(Job, job.id)
        assert held is not None
        held.state, held.locked_by = "running", "first"
        held.lease_until = service.now() + timedelta(seconds=60)
        await session.commit()
    await _no_run_worker(db)
    sessions = conversation_run_queue_worker._session_factory()

    assert await site.runs_held_by_workers(db, [run.id], sessions) == {run.id}
    async with TestSession() as session:
        held = await session.get(Job, job.id)
        assert held is not None
        held.lease_until = service.now() - timedelta(seconds=1)
        await session.commit()
    assert await site.runs_held_by_workers(db, [run.id], sessions) == set()


async def test_an_accepted_resume_goes_back_to_the_api_when_no_run_worker_is_left(
    db: AsyncSession,
    saver: InMemorySaver,
    private_scopes: PrivateScopes,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(settings, "chat_run_execution", "worker")
    await _alive(_run_worker())
    case = await seed_deferred(db, private_scopes.first, saver=saver)
    await enqueue_run(db, case.context, run_id=case.run_id)
    await db.commit()
    start = AsyncMock()
    monkeypatch.setattr(conversation_run_queue_worker, "start_conversation_run", start)
    await delivery.dispatch_ag_ui_run(case.run_id)
    start.assert_not_awaited()
    monkeypatch.setattr(settings, "chat_run_execution", "api")
    await delivery.recover_ag_ui_deliveries()
    start.assert_not_awaited()
    await _no_run_worker(db)

    await delivery.recover_ag_ui_deliveries()

    start.assert_awaited_once()


async def test_draining_worker_leaves_pending_input_for_the_api_after_rollback(
    db: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    await _alive(_run_worker())
    site.serve_runs(True)
    monkeypatch.setattr(settings, "chat_run_execution", "worker")
    conversation_id, input_id = await _queued(db)

    assert (
        await conversation_run_queue_worker.dispatch_next_for_conversation(conversation_id) is None
    )
    assert not await _jobs()
    item = await db.get(ConversationRunInput, input_id)
    assert item is not None and item.run_id is None

    site.serve_runs(False)
    monkeypatch.setattr(settings, "chat_run_execution", "api")
    seen: list[Any] = []
    _executor(seen, monkeypatch)
    assert await conversation_run_queue_worker.recover_conversation_queue() == 1
    [task_id] = conversation_run_worker.get_run_task_registry().active_run_ids()
    task = conversation_run_worker.get_run_task_registry().get(task_id)
    assert task is not None
    await task
    assert len(seen) == 1 and not await _jobs()


async def test_a_stopping_worker_gives_back_the_job_of_a_run_it_only_watches(
    db: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    run, _ = await _handed(db, monkeypatch)
    await conversation_run_service.transition_run(db, run, "running", worker_instance_id="other")
    await db.commit()
    worker = _run_worker("leaving")
    site.stop_serving()

    await worker.run_once()
    await worker.drain()

    [job] = await _jobs()
    assert (job.state, job.error_code, job.attempts) == ("queued", "worker_stopping", 1)
    await db.refresh(run)
    assert run.status == "running"


async def test_a_run_that_cannot_be_started_does_not_hold_its_worker_forever(
    db: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    from app.conversation_runs import jobs as run_jobs
    from app.services import conversation_run_queue_launch

    run, _ = await _handed(db, monkeypatch)
    attempts: list[uuid.UUID] = []

    async def refused(input_id: uuid.UUID, *, expected_run_id: uuid.UUID) -> None:
        assert expected_run_id == run.id
        attempts.append(input_id)

    monkeypatch.setattr(conversation_run_queue_launch, "launch_claimed_input_here", refused)
    monkeypatch.setattr(run_jobs, "_POLL_SECONDS", 0)
    worker = _run_worker("trying")

    await worker.run_once()
    await worker.drain()

    [job] = await _jobs()
    assert (job.state, job.error_code) == ("queued", "run_not_started")
    assert len(attempts) == 3


async def test_the_worker_that_claims_a_dead_workers_job_takes_the_stale_run_over(
    db: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    from app.conversation_runs import jobs as run_jobs

    run, _ = await _handed(db, monkeypatch)
    await conversation_run_service.transition_run(db, run, "running", worker_instance_id="dead")
    run.heartbeat_at = service.now().replace(tzinfo=None) - timedelta(hours=1)
    await db.commit()
    taken: list[uuid.UUID] = []

    async def take_over(run_id: uuid.UUID) -> None:
        taken.append(run_id)
        async with TestSession() as session:
            current = await session.get(ConversationRun, run_id)
            assert current is not None
            await conversation_run_service.transition_run(session, current, "completed")
            await session.commit()

    monkeypatch.setattr(run_jobs, "_take_over", take_over)
    monkeypatch.setattr(run_jobs, "_TAKEOVER_SECONDS", 0)
    worker = _run_worker("second")

    await worker.run_once()
    await worker.drain()

    [job] = await _jobs()
    assert (job.state, job.result) == ("succeeded", {"status": "completed"})
    assert taken == [run.id]


@pytest.mark.parametrize("owner", ["worker", "api"])
async def test_orphaned_resume_settles_waiters_after_its_stale_state_commits(
    db: AsyncSession, monkeypatch: pytest.MonkeyPatch, owner: str
) -> None:
    from app.approvals import waiters
    from app.authz.org_context import OrgContext

    run, _ = await _handed(db, monkeypatch)
    run.source = "resume"
    await conversation_run_service.transition_run(db, run, "running", worker_instance_id="dead")
    run.heartbeat_at = service.now().replace(tzinfo=None) - timedelta(hours=1)
    await db.commit()
    observed = []

    async def settle(run_id: uuid.UUID, status: str, context: OrgContext, *_: object) -> None:
        async with TestSession() as reader:
            current = await reader.get(ConversationRun, run_id)
            assert current is not None and current.status == status
        observed.append((run_id, status, context))

    monkeypatch.setattr(waiters, "settle", settle)
    if owner == "worker":
        worker = _run_worker("replacement")
        await worker.run_once()
        await worker.drain()
        [job] = await _jobs()
        assert (job.state, job.result) == ("succeeded", {"status": "stale"})
    else:
        await _no_run_worker(db)
        await conversation_run_service.sweep_stale_conversation_runs(session_factory=TestSession)

    assert observed == [(run.id, "stale", OWNER)]


@pytest.mark.parametrize("status", ["failed", "canceled"])
async def test_reclaimed_terminal_resume_retries_when_its_waiters_cannot_settle(
    db: AsyncSession, monkeypatch: pytest.MonkeyPatch, status: Literal["failed", "canceled"]
) -> None:
    from app.approvals import waiters

    run, _ = await _handed(db, monkeypatch)
    run.source = "resume"
    if status == "canceled":
        await conversation_run_service.request_cancel_run(db, run)
    await conversation_run_service.transition_run(db, run, status)
    await db.commit()
    settle = AsyncMock(side_effect=ConnectionError("settlement interrupted"))
    monkeypatch.setattr(waiters, "settle", settle)
    worker = _run_worker("replacement")

    await worker.run_once()
    await worker.drain()

    [job] = await _jobs()
    assert job.state == "queued"
    settle.assert_awaited_once_with(run.id, status, OWNER)


async def test_shutdown_keeps_a_task_registered_during_the_shutdown_snapshot(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    registry = conversation_run_worker.RunTaskRegistry()
    saving, saved = asyncio.Event(), asyncio.Event()

    async def hold_intent(_: list[Any]) -> None:
        saving.set()
        await saved.wait()

    monkeypatch.setattr(conversation_run_worker, "_persist_shutdown_intent", hold_intent)
    shutdown = asyncio.create_task(registry.shutdown())
    await saving.wait()
    run_id = uuid.uuid4()

    async def waits() -> None:
        await asyncio.Event().wait()

    late = asyncio.create_task(waits())
    registry.start(run_id, late)
    saved.set()
    await shutdown

    assert registry.get(run_id) is late
    assert registry.request_cancel(run_id, reason="shutdown")
    with pytest.raises(asyncio.CancelledError):
        await late


async def test_a_run_job_cannot_be_canceled_independently_from_its_run(
    db: AsyncSession,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from app.exceptions import ConflictError
    from app.routers.jobs import cancel_job

    run, job = await _handed(db, monkeypatch)
    with pytest.raises(ConflictError, match="채팅"):
        await cancel_job(job.id, db, None, OWNER)
    persisted = await db.get(Job, job.id)
    await db.refresh(run)
    assert persisted is not None and persisted.state == "queued" and not persisted.cancel_requested
    assert run.status == "queued" and run.cancel_requested_at is None


async def test_a_chat_task_stops_at_lease_loss_and_late_dispatch_cannot_start() -> None:
    registry = conversation_run_worker.RunTaskRegistry()
    lost = asyncio.Event()
    started: list[uuid.UUID] = []

    async def body(run_id: uuid.UUID) -> None:
        started.append(run_id)
        await asyncio.Event().wait()

    first, late = uuid.uuid4(), uuid.uuid4()
    with site.holding_job_lease(first, lost):
        task = asyncio.create_task(body(first))
        registry.start(first, task)
        await asyncio.sleep(0)
        lost.set()
        late_task = asyncio.create_task(body(late))
        registry.start(first, late_task)
        await asyncio.gather(task, late_task, return_exceptions=True)
    assert task.cancelled() and late_task.cancelled()
    assert started == [first] and not registry.active_run_ids()


async def test_shutdown_cannot_acknowledge_a_run_while_its_lost_owner_unwinds(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    registry = conversation_run_worker.RunTaskRegistry()
    run_id = uuid.uuid4()
    unwinding, released = asyncio.Event(), asyncio.Event()
    intent = AsyncMock()
    monkeypatch.setattr(conversation_run_worker, "_persist_shutdown_intent", intent)

    async def body() -> None:
        try:
            await asyncio.Event().wait()
        except asyncio.CancelledError:
            unwinding.set()
            await released.wait()

    old = asyncio.create_task(body())
    registry.start(run_id, old)
    await asyncio.sleep(0)
    assert registry.request_cancel(run_id, reason="ownership_lost")
    await unwinding.wait()
    shutdown = asyncio.create_task(registry.shutdown())
    await asyncio.sleep(0)
    assert not shutdown.done()
    assert not registry.request_cancel(run_id, reason="shutdown")
    assert registry.cancel_reason(run_id) == "ownership_lost"
    intent.assert_awaited_once_with([])
    released.set()
    await shutdown
    assert old.done()


async def _submit_chat(client: AsyncClient, cid: uuid.UUID) -> Response:
    return await client.post(
        f"/api/conversations/{cid}/ag-ui/runs", json=ag_ui_run_input(cid, runId="job-turn")
    )


async def _accepted_input(db: AsyncSession, cid: uuid.UUID) -> ConversationRunInput:
    receipt = await db.get(AgUiCommandReceipt, (cid, "job-turn"))
    assert receipt is not None and receipt.input_id is not None
    item = await db.get(ConversationRunInput, receipt.input_id, populate_existing=True)
    assert item is not None
    return item


@pytest.mark.usefixtures("detached_reader")
async def test_ag_ui_turn_is_claimed_with_its_job_and_started_by_the_worker(
    client: AsyncClient, db: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    seen: list[Any] = []
    _executor(seen, monkeypatch)
    monkeypatch.setattr(settings, "chat_run_execution", "worker")
    worker = _run_worker()
    await _alive(worker)
    cid = await seed_conversation_with_agent()

    response = await _submit_chat(client, cid)
    assert response.status_code == 200, response.text
    stored = await _accepted_input(db, cid)
    run_id = stored.run_id
    assert run_id is not None and seen == []
    [job] = await _jobs()
    assert job.payload == {"run_id": str(run_id), "input_id": str(stored.id)}
    assert job.idempotency_key == str(run_id)

    assert await worker.run_once() == 1
    await worker.drain()
    assert len(seen) == 1
    async with TestSession() as reader:
        run = await reader.get(ConversationRun, run_id)
        assert run is not None and run.status == "completed"


@pytest.mark.usefixtures("detached_reader")
async def test_ag_ui_turn_runs_locally_without_a_run_worker(
    client: AsyncClient, db: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    local = AsyncMock()
    monkeypatch.setattr(conversation_run_queue_worker, "start_conversation_run", local)
    monkeypatch.setattr(settings, "chat_run_execution", "worker")
    cid = await seed_conversation_with_agent()
    response = await _submit_chat(client, cid)
    assert response.status_code == 200, response.text
    item = await _accepted_input(db, cid)
    assert item.run_id is not None
    local.assert_awaited_once()
    assert local.await_args is not None
    assert local.await_args.kwargs["run_id"] == item.run_id
    assert await _jobs() == []


@pytest.mark.usefixtures("detached_reader")
async def test_ag_ui_input_stays_pending_if_its_physical_run_job_cannot_be_issued(
    client: AsyncClient, db: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(settings, "chat_run_execution", "worker")
    await _alive(_run_worker())
    cid = await seed_conversation_with_agent()

    async def broken(*_: Any, **__: Any) -> None:
        raise RuntimeError("the queue is unavailable")

    with monkeypatch.context() as fixture:
        fixture.setattr(conversation_run_queue_worker, "enqueue_run", broken)
        response = await _submit_chat(client, cid)
    assert response.status_code == 200, response.text
    stored = await _accepted_input(db, cid)
    assert stored.status == "pending" and stored.run_id is None
    async with TestSession() as reader:
        runs = await reader.scalars(
            select(ConversationRun).where(ConversationRun.conversation_id == cid)
        )
        assert runs.all() == []
    assert await _jobs() == []

    await conversation_run_queue_worker.dispatch_next_for_conversation(cid)
    same = await _accepted_input(db, cid)
    assert same.id == stored.id and same.run_id is not None
    [job] = await _jobs()
    assert job.payload == {"run_id": str(same.run_id), "input_id": str(same.id)}


@pytest.mark.parametrize("key", ["team_reply_resume", "team_question_start"])
async def test_private_continuations_require_a_compatible_worker(db, key):
    cid, iid = await _queued(db)
    claimed = await conversation_run_queue_service.claim_next_input(
        db, conversation_id=cid, context=OWNER
    )
    assert claimed
    run = claimed.run
    run.metadata_json = {
        **(run.metadata_json or {}),
        "team_worker_version": 4,
        key: str(uuid.uuid4()),
    }
    await db.flush()
    job = await enqueue_run(db, OWNER, run_id=run.id, input_id=iid)
    await db.commit()
    assert job.type == site.TEAM_RUN_JOB
    old = Worker(
        worker_id="older",
        maker=TestSession,
        types=tuple(t for t in site.CHAT_JOBS if t != site.TEAM_RUN_JOB),
    )
    new = Worker(worker_id="current", maker=TestSession, types=site.CHAT_JOBS)
    await _alive(old)
    assert await old.run_once() == 0
    assert await site.runs_held_by_workers(db, [run.id], TestSession) == {run.id}
    await _alive(new)
    assert await old.run_once() == 0
    claim = await service.claim(db, worker_id=new.worker_id, types=new.types, lease={})
    assert claim and claim.job_id == job.id and claim.attempt == 1
