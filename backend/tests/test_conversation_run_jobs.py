"""A chat run handed to the workers: accepted by the API, executed by a job worker."""

from __future__ import annotations

import uuid
from collections.abc import AsyncGenerator, Iterator
from datetime import timedelta
from typing import Any
from unittest.mock import AsyncMock

import pytest
from langgraph.checkpoint.memory import InMemorySaver
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import settings
from app.conversation_runs import site
from app.conversation_runs.site import RUN_JOB
from app.conversation_runs.status import conversation_status
from app.jobs import registry, service
from app.jobs.worker import Worker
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
from tests.authz.org_context_fixture import org_fixture as org_fixture
from tests.authz.private_scope_fixture import PrivateScopes
from tests.authz.private_scope_fixture import private_scopes as private_scopes
from tests.authz.unit_scope_fixture import unit_context
from tests.conftest import TEST_USER_ID, TestSession
from tests.integration._seed import seed_conversation_with_agent

OWNER = unit_context(TEST_USER_ID)


@pytest.fixture(autouse=True)
def _isolated() -> Iterator[None]:
    saved = dict(registry._TYPES)  # noqa: SLF001
    site.forget_workers()
    conversation_run_worker.reset_run_task_registry_for_tests(
        conversation_run_worker.RunTaskRegistry(worker_instance_id="this-process")
    )
    yield
    site.serve_runs(False)
    registry._TYPES.clear()  # noqa: SLF001
    registry._TYPES.update(saved)  # noqa: SLF001


def _run_worker(name: str = "runs-1") -> Worker:
    return Worker(worker_id=name, concurrency=2, maker=TestSession, types=(RUN_JOB,))


async def _alive(worker: Worker) -> None:
    await worker._beat_worker()  # noqa: SLF001 - what the worker loop does every poll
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


async def test_runs_stay_in_the_accepting_process_by_default(
    db: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    seen: list[Any] = []
    _executor(seen, monkeypatch)
    await _alive(_run_worker())  # a worker is there, but the operator has not switched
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
    sessions = conversation_run_queue_worker._session_factory()  # noqa: SLF001
    assert await site.runs_on_worker(sessions) is False

    # A worker for other job types does not count, nor one that stopped reporting.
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


async def test_a_handed_run_is_started_and_finished_by_the_worker_only(
    db: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(settings, "chat_run_execution", "worker")
    seen: list[Any] = []
    _executor(seen, monkeypatch)
    worker = _run_worker()
    await _alive(worker)
    conversation_id, input_id = await _queued(db)

    claimed = await conversation_run_queue_worker.dispatch_next_for_conversation(conversation_id)

    # Accepted: the run and its job exist, nothing runs in the accepting process.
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
    # The API's own recovery sweep leaves a handed claim to the workers.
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

    for _ in range(3):
        if not await worker.run_once():
            break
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
    # The first worker ended the run and died before it could report the job.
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
    assert seen == []  # the run is not executed a second time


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
    # The user moved on with a new message: the old approval no longer describes it.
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
    await db.commit()
    started: list[uuid.UUID] = []

    async def start(**launch: Any) -> None:
        # Stands for the run itself: it begins and ends in the worker that started it.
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

    assert await delivery.dispatch_ag_ui_run(case.run_id) is None  # nothing started here

    assert started == []
    [job] = await _jobs()
    assert job.payload == {"run_id": str(case.run_id)}
    assert (job.tenant_id, job.org_id, job.actor_id) == (
        scope.tenant_id,
        scope.org_id,
        scope.user_id,
    )
    # The API's recovery sweep finds the same accepted run again: still one job, not started.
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
    # Its worker began the run, enrolled it for recovery and died.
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

    # The API's sweep does not pull the run into its own process...
    assert await sweep() == 0 and taken == []
    # ...the worker that claims the job takes exactly that run...
    assert await sweep(run_id=uuid.uuid4()) == 0 and taken == []
    assert await sweep(run_id=run.id) == 1 and taken == [run.id]
    # ...and once no job is responsible any more, the sweep recovers it as before.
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
    await db.commit()
    start = AsyncMock()
    monkeypatch.setattr(conversation_run_queue_worker, "start_conversation_run", start)
    await delivery.dispatch_ag_ui_run(case.run_id)
    [job] = await _jobs()
    async with TestSession() as session:
        held = await session.get(Job, job.id)
        assert held is not None
        held.state = "failed"  # every claim was lost before a worker could start the run
        await session.commit()
    start.assert_not_awaited()

    await delivery.dispatch_ag_ui_run(case.run_id)

    start.assert_awaited_once()
    assert len(await _jobs()) == 1
