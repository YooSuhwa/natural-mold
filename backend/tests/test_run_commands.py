"""An edit, a regeneration or an interrupt answer handed to a run worker.

The accepting transaction stores the command sealed with the run and issues the job; the
worker opens it again, rebuilds the execution from the checkpoint and starts the run.
"""

from __future__ import annotations

import json
import uuid
from collections.abc import AsyncGenerator, Iterator
from typing import Any

import pytest
from httpx import AsyncClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import settings
from app.conversation_runs import site
from app.conversation_runs.commands import StoredCommand
from app.conversation_runs.site import RUN_JOB
from app.exceptions import ConflictError
from app.jobs import registry
from app.jobs.worker import Worker
from app.models.approval_request import ApprovalRequest
from app.models.conversation import Conversation
from app.models.conversation_run import ConversationRun
from app.models.conversation_run_input import ConversationRunInput
from app.models.job import Job, JobWorker
from app.models.user import User
from app.services import (
    conversation_run_queue_service,
    conversation_run_queue_worker,
    conversation_run_worker,
)
from app.services.ag_ui_delivery_scope import require_mutable_branch
from app.workflows import tool_waits
from tests.authz.g03_support import (
    approval_payload,
    commands_url,
    respond_command,
    resume_runs,
    seed_conversation,
    seed_interrupted,
)
from tests.authz.unit_scope_fixture import unit_context
from tests.conftest import TEST_USER_ID, TestSession
from tests.test_approval_inbox import _request as _inbox_request

OWNER = unit_context(TEST_USER_ID)
_LOCAL_START = "app.routers.conversation_agent_protocol.start_conversation_run"
_FORK = "app.routers.conversation_agent_protocol_commands._fork_overwrite_input"
_RAW_ACTIONS = (
    "app.routers.conversation_agent_protocol_resume_redaction._raw_pending_actions_by_interrupt"
)
EDIT = {
    "decisions": [
        {"type": "approve"},
        {"type": "edit", "edited_action": {"args": {"to": "b@example.com", "key": "<redacted>"}}},
    ]
}


@pytest.fixture(autouse=True)
def _isolated(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    saved = dict(registry._TYPES)  # noqa: SLF001
    site.forget_workers()
    conversation_run_worker.reset_run_task_registry_for_tests(
        conversation_run_worker.RunTaskRegistry(worker_instance_id="this-process")
    )
    monkeypatch.setattr(settings, "chat_run_execution", "worker")
    yield
    site.serve_runs(False)
    registry._TYPES.clear()  # noqa: SLF001
    registry._TYPES.update(saved)  # noqa: SLF001


async def _run_worker() -> Worker:
    worker = Worker(worker_id="runs-1", concurrency=2, maker=TestSession, types=(RUN_JOB,))
    await worker._beat_worker()  # noqa: SLF001 - what the worker loop does every poll
    site.forget_workers()
    return worker


async def _no_run_worker(db: AsyncSession) -> None:
    for row in await db.scalars(select(JobWorker)):
        await db.delete(row)
    await db.commit()
    site.forget_workers()


def _local_starts(monkeypatch: pytest.MonkeyPatch) -> list[dict[str, Any]]:
    """What the accepting process started itself."""
    started: list[dict[str, Any]] = []

    async def start(**kwargs: Any) -> None:
        started.append(kwargs)

    monkeypatch.setattr(_LOCAL_START, start)
    return started


def _executors(monkeypatch: pytest.MonkeyPatch) -> dict[str, list[Any]]:
    """What the worker's executors received: ``run`` (a start or a fork) and ``resume``."""
    seen: dict[str, list[Any]] = {"run": [], "resume": []}

    def recording(kind: str) -> Any:
        async def executor(cfg: Any, payload: Any, **_: Any) -> AsyncGenerator[str, None]:
            seen[kind].append(payload)
            seen.setdefault("cfg", []).append(cfg)
            if False:
                yield ""

        return executor

    monkeypatch.setattr(
        conversation_run_queue_worker, "execute_agent_stream_langgraph", recording("run")
    )
    monkeypatch.setattr(
        conversation_run_queue_worker, "resume_agent_stream_langgraph", recording("resume")
    )
    return seen


def _forks(monkeypatch: pytest.MonkeyPatch) -> list[dict[str, Any]]:
    built: list[dict[str, Any]] = []

    async def fork(**kwargs: Any) -> dict[str, Any]:
        built.append(kwargs)
        return {"messages": [{"role": "user", "content": "forked"}]}

    monkeypatch.setattr(_FORK, fork)
    return built


def _raw_actions(monkeypatch: pytest.MonkeyPatch) -> None:
    """The checkpoint holds the unmasked arguments the client only saw masked."""

    async def raw(_conversation: Any, _pending: Any, **_: Any) -> dict[str, Any]:
        return {
            "intr-1": [
                {"name": "execute_in_skill", "args": {"command": "python a.py"}},
                {"name": "send_email", "args": {"to": "a@example.com", "key": "raw-secret"}},
            ]
        }

    monkeypatch.setattr(_RAW_ACTIONS, raw)


async def _jobs() -> list[Job]:
    async with TestSession() as db:
        return list(await db.scalars(select(Job).where(Job.type == RUN_JOB)))


async def _stored(run_id: uuid.UUID | str) -> ConversationRunInput:
    async with TestSession() as db:
        row = await db.scalar(
            select(ConversationRunInput).where(
                ConversationRunInput.run_id == uuid.UUID(str(run_id))
            )
        )
    assert row is not None
    return row


async def _run(run_id: uuid.UUID | str) -> ConversationRun:
    async with TestSession() as db:
        run = await db.get(ConversationRun, uuid.UUID(str(run_id)))
    assert run is not None
    return run


async def _fork(client: AsyncClient, conversation: Conversation, **params: Any) -> Any:
    return await client.post(
        commands_url(conversation),
        json={
            "id": "fork",
            "method": "run.start",
            "params": {"checkpoint": {"checkpoint_id": "ck-before-user"}, **params},
        },
    )


async def _work(worker: Worker) -> None:
    assert await worker.run_once() == 1
    await worker.drain()


async def test_an_edit_is_accepted_with_its_job_and_started_by_the_worker(
    client: AsyncClient, db: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    local, seen, forks = _local_starts(monkeypatch), _executors(monkeypatch), _forks(monkeypatch)
    worker = await _run_worker()
    conversation = await seed_conversation(db)

    response = await _fork(
        client, conversation, input={"messages": [{"role": "user", "content": "고친 질문"}]}
    )

    assert response.status_code == 200, response.text
    run_id = response.json()["result"]["run_id"]
    # The accepting process neither started the run nor rebuilt the fork.
    assert local == [] and forks == []
    stored = await _stored(run_id)
    [job] = await _jobs()
    assert job.payload == {"run_id": run_id, "input_id": str(stored.id)}
    assert (stored.source, stored.status, stored.checkpoint_id) == (
        "edit",
        "claimed",
        "ck-before-user",
    )
    # Sealed: neither the job nor the stored row carries what the person wrote.
    assert set(stored.input_payload) == {"sealed"}
    assert "고친 질문" not in json.dumps([stored.input_payload, job.payload], ensure_ascii=False)

    await _work(worker)

    [fork] = forks
    assert fork["checkpoint_id"] == "ck-before-user"
    assert [message.content for message in fork["append_messages"]] == ["고친 질문"]
    assert fork["drop_trailing_assistant"] is False
    assert seen["run"] == [{"messages": [{"role": "user", "content": "forked"}]}]
    assert seen["resume"] == []
    run = await _run(run_id)
    assert (run.status, run.source) == ("completed", "edit")
    assert (await _stored(run_id)).input_payload == {}  # discarded once the run ended


async def test_a_regeneration_is_rebuilt_by_the_worker_without_new_input(
    client: AsyncClient, db: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    local, seen, forks = _local_starts(monkeypatch), _executors(monkeypatch), _forks(monkeypatch)
    worker = await _run_worker()
    conversation = await seed_conversation(db)

    response = await _fork(client, conversation, input={})

    assert response.status_code == 200, response.text
    run_id = response.json()["result"]["run_id"]
    assert local == [] and (await _stored(run_id)).source == "regenerate"

    await _work(worker)

    [fork] = forks
    assert (fork["append_messages"], fork["drop_trailing_assistant"]) == ([], True)
    assert len(seen["run"]) == 1
    assert (await _run(run_id)).status == "completed"


async def test_an_edit_runs_here_without_a_run_worker(
    client: AsyncClient, db: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    local, forks = _local_starts(monkeypatch), _forks(monkeypatch)
    conversation = await seed_conversation(db)  # switched, but nobody serves

    response = await _fork(
        client, conversation, input={"messages": [{"role": "user", "content": "고친 질문"}]}
    )

    assert response.status_code == 200, response.text
    assert len(local) == 1 and len(forks) == 1 and await _jobs() == []
    assert (
        await db.scalar(
            select(ConversationRunInput).where(
                ConversationRunInput.conversation_id == conversation.id
            )
        )
        is None
    )


async def test_an_interrupt_answer_is_stored_as_submitted_and_restored_by_the_worker(
    client: AsyncClient, db: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    local, seen = _local_starts(monkeypatch), _executors(monkeypatch)
    _raw_actions(monkeypatch)
    worker = await _run_worker()
    conversation = await seed_conversation(db)
    parent_id = await seed_interrupted(db, conversation, approval_payload())

    response = await client.post(commands_url(conversation), json=respond_command(EDIT))

    assert response.status_code == 200, response.text
    assert response.json()["type"] == "success", response.text
    run_id = response.json()["result"]["run_id"]
    assert local == []
    stored = await _stored(run_id)
    [job] = await _jobs()
    assert job.payload == {"run_id": run_id, "input_id": str(stored.id)}
    assert (stored.source, set(stored.input_payload)) == ("resume", {"sealed"})
    # The masked argument is restored from the checkpoint by the worker, never stored.
    assert "raw-secret" not in json.dumps([stored.input_payload, job.payload])
    run = await _run(run_id)
    assert (run.status, run.parent_run_id) == ("queued", parent_id)

    await _work(worker)

    [answer] = seen["resume"]
    assert answer["decisions"][0] == {"type": "approve"}
    assert answer["decisions"][1]["edited_action"] == {
        "name": "send_email",  # the slot's tool, filled from the pending action
        "args": {"to": "b@example.com", "key": "raw-secret"},
    }
    assert seen["run"] == [] and (await _run(run_id)).status == "completed"
    assert (await _stored(run_id)).input_payload == {}


async def test_an_inbox_decision_is_recorded_here_and_resumed_by_the_worker(
    client: AsyncClient, db: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    local, seen = _local_starts(monkeypatch), _executors(monkeypatch)
    _raw_actions(monkeypatch)
    conversation, row = await _inbox_request(db)
    worker = await _run_worker()

    result = await client.post(f"/api/approvals/{row.id}/decision", json=EDIT)

    assert result.status_code == 200, result.text
    assert (result.json()["status"], result.json()["channel"]) == ("edited", "inbox")
    [resumed] = await resume_runs(db, conversation)
    await db.refresh(row)
    # The decision, the resumed run and its job were committed together by the API.
    assert (row.resumed_run_id, row.decided_by) == (resumed.id, TEST_USER_ID)
    [job] = await _jobs()
    assert job.payload["run_id"] == str(resumed.id) and local == []

    await _work(worker)

    [answer] = seen["resume"]
    assert answer["decisions"][1]["edited_action"]["args"]["key"] == "raw-secret"
    assert (await _run(resumed.id)).status == "completed"


async def test_an_answer_is_not_accepted_when_its_job_cannot_be_issued(
    client: AsyncClient, db: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    """One transaction: the decision, the resumed run and its job stand or fall together."""
    _local_starts(monkeypatch)
    _raw_actions(monkeypatch)
    conversation, row = await _inbox_request(db, source="CHAT")
    await _run_worker()

    async def broken(*_: Any, **__: Any) -> None:
        raise RuntimeError("the queue is unavailable")

    monkeypatch.setattr("app.routers.conversation_protocol_fork.enqueue_stored_run", broken)
    with pytest.raises(RuntimeError):
        await client.post(commands_url(conversation), json=respond_command(EDIT))

    async with TestSession() as other:
        fresh = await other.get(ApprovalRequest, row.id)
        assert fresh is not None and fresh.status == "pending" and fresh.resumed_run_id is None
        assert await resume_runs(other, conversation) == []
        stored = await other.scalar(
            select(ConversationRunInput).where(
                ConversationRunInput.conversation_id == conversation.id
            )
        )
        assert stored is None
    assert await _jobs() == []


@pytest.mark.parametrize("unavailable", ["parent", "user"])
async def test_a_rejected_resume_settles_its_waiters(
    client: AsyncClient, db: AsyncSession, monkeypatch: pytest.MonkeyPatch, unavailable: str
) -> None:
    _local_starts(monkeypatch)
    seen = _executors(monkeypatch)
    settled: list[tuple[uuid.UUID, str]] = []

    async def settle(run_id: uuid.UUID, status: str, *_: Any) -> None:
        settled.append((run_id, status))

    monkeypatch.setattr("app.approvals.waiters.settle_best_effort", settle)
    worker = await _run_worker()
    conversation = await seed_conversation(db)
    parent_id = await seed_interrupted(db, conversation, approval_payload())
    response = await client.post(
        commands_url(conversation),
        json=respond_command({"decisions": [{"type": "approve"}, {"type": "approve"}]}),
    )
    run_id = response.json()["result"]["run_id"]
    async with TestSession() as other:
        if unavailable == "parent":
            parent = await other.get(ConversationRun, parent_id)
            assert parent is not None
            parent.status = "failed"
        else:
            user = await other.get(User, TEST_USER_ID)
            assert user is not None
            user.is_active = False
        await other.commit()

    await _work(worker)

    run = await _run(run_id)
    expected = "run_command_unavailable" if unavailable == "parent" else "queue_user_unavailable"
    assert (run.status, run.error_code) == ("failed", expected)
    assert seen == {"run": [], "resume": []}
    assert (await _stored(run_id)).status == "failed"
    # Whatever waited for this decision (a schedule, an API run, a workflow step) is told.
    assert settled == [(uuid.UUID(run_id), "failed")]


async def test_a_command_sealed_for_one_run_does_not_open_for_another(
    client: AsyncClient, db: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    _local_starts(monkeypatch)
    seen, forks = _executors(monkeypatch), _forks(monkeypatch)
    worker = await _run_worker()
    runs = []
    for text in ("하나", "둘"):
        conversation = await seed_conversation(db)
        response = await _fork(
            client, conversation, input={"messages": [{"role": "user", "content": text}]}
        )
        runs.append(uuid.UUID(response.json()["result"]["run_id"]))
    # The second run's stored command is replaced with the first run's sealed blob.
    async with TestSession() as other:
        rows = {
            row.run_id: row
            for row in await other.scalars(
                select(ConversationRunInput).where(ConversationRunInput.run_id.in_(runs))
            )
        }
        rows[runs[1]].input_payload = dict(rows[runs[0]].input_payload)
        await other.commit()

    while await worker.run_once():
        await worker.drain()
    await worker.drain()

    swapped = await _run(runs[1])
    assert (swapped.status, swapped.error_code) == ("failed", "run_command_unavailable")
    assert (await _run(runs[0])).status == "completed"
    assert [fork["append_messages"][0].content for fork in forks] == ["하나"]
    assert len(seen["run"]) == 1


async def test_the_api_starts_a_stored_command_itself_once_no_run_worker_is_left(
    client: AsyncClient, db: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    _local_starts(monkeypatch)
    seen = _executors(monkeypatch)
    await _run_worker()
    conversation = await seed_conversation(db)
    await seed_interrupted(db, conversation, approval_payload())
    response = await client.post(
        commands_url(conversation),
        json=respond_command({"decisions": [{"type": "approve"}, {"type": "approve"}]}),
    )
    run_id = uuid.UUID(response.json()["result"]["run_id"])
    assert await conversation_run_queue_worker.recover_conversation_queue() == 0
    await _no_run_worker(db)

    assert await conversation_run_queue_worker.recover_conversation_queue() == 1
    task = conversation_run_worker.get_run_task_registry().get(run_id)
    assert task is not None
    await task

    assert len(seen["resume"]) == 1 and (await _run(run_id)).status == "completed"


async def test_a_stored_command_is_not_a_queue_item(
    client: AsyncClient, db: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    _local_starts(monkeypatch)
    _forks(monkeypatch)
    await _run_worker()
    conversation = await seed_conversation(db)
    await _fork(client, conversation, input={"messages": [{"role": "user", "content": "고침"}]})

    listed = await conversation_run_queue_service.list_inputs(
        db, conversation_id=conversation.id, context=OWNER
    )

    assert listed == []


async def test_the_worker_resumes_with_the_configuration_the_accepting_process_used(
    client: AsyncClient, db: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The path of the first run and the workflow step's rules are applied where the run
    starts, not only where the decision was recorded."""
    _local_starts(monkeypatch)
    seen = _executors(monkeypatch)
    _raw_actions(monkeypatch)
    conversation, row = await _inbox_request(db)  # asked by a scheduled run
    parent = await db.get(ConversationRun, row.run_id)
    assert parent is not None
    adapted: list[uuid.UUID] = []
    resolved: list[dict[str, Any]] = []
    real_adapt = tool_waits.adapt_resume
    real_resolve = conversation_run_queue_worker.resolve_agent_context

    async def adapt(db_: AsyncSession, run: ConversationRun, cfg: Any) -> None:
        # Only the process that starts the run reads this binding at call time; the
        # accepting route holds its own import and its configuration is discarded.
        adapted.append(run.id)
        await real_adapt(db_, run, cfg)

    async def resolve(*args: Any, **kwargs: Any) -> Any:
        resolved.append(kwargs)
        return await real_resolve(*args, **kwargs)

    monkeypatch.setattr(tool_waits, "adapt_resume", adapt)
    monkeypatch.setattr(conversation_run_queue_worker, "resolve_agent_context", resolve)
    worker = await _run_worker()

    result = await client.post(f"/api/approvals/{row.id}/decision", json=EDIT)
    assert result.status_code == 200, result.text
    await _work(worker)

    [resumed] = await resume_runs(db, conversation)
    assert (resumed.status, resumed.error_code) == ("completed", None)
    [cfg] = seen["cfg"]
    assert cfg.run_path == "trigger"  # not the default chat path
    assert adapted == [parent.id]
    assert resolved[-1]["checkpoint_id"] is None and "include_subagents" not in resolved[-1]
    # A goal follow-up's resume runs without child agents, as the follow-up itself did.
    parent.metadata_json = {"goal_followup_input_id": "an-input"}
    assert StoredCommand("resume", {}, None, [], parent).restricted is True


async def test_the_branch_cannot_change_under_a_command_that_waits_for_a_worker(
    client: AsyncClient, db: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    _local_starts(monkeypatch)
    _executors(monkeypatch)
    _forks(monkeypatch)
    worker = await _run_worker()
    conversation = await seed_conversation(db)
    await require_mutable_branch(db, conversation.id)  # nothing accepted yet

    await _fork(client, conversation, input={"messages": [{"role": "user", "content": "고침"}]})

    with pytest.raises(ConflictError):
        await require_mutable_branch(db, conversation.id)
    await _work(worker)
    await require_mutable_branch(db, conversation.id)  # started: the guard is lifted


async def test_a_stored_command_is_not_part_of_the_conversations_history(
    client: AsyncClient, db: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    _local_starts(monkeypatch)
    _forks(monkeypatch)
    await _run_worker()
    conversation = await seed_conversation(db)
    await _fork(client, conversation, input={"messages": [{"role": "user", "content": "고침"}]})

    history = await client.get(f"/api/conversations/{conversation.id}/history")

    assert history.status_code == 200, history.text
    assert history.json()["inputs"] == []
    assert "sealed" not in history.text
