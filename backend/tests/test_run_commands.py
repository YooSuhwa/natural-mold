"""An edit, a regeneration or an interrupt answer handed to a run worker.

The accepting transaction stores the command sealed with the run and issues the job; the
worker opens it again, rebuilds the execution from the checkpoint and starts the run.
"""

from __future__ import annotations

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
from app.jobs import registry
from app.jobs.worker import Worker
from app.models.conversation_run import ConversationRun
from app.models.job import Job
from app.services import (
    conversation_run_queue_worker,
    conversation_run_worker,
)
from app.workflows import tool_waits
from tests.authz.g03_support import (
    resume_runs,
)
from tests.conftest import TEST_USER_ID, TestSession
from tests.test_approval_inbox import _request as _inbox_request

_RAW_ACTIONS = "app.services.conversation_resume_checkpoint_args._raw_pending_actions_by_interrupt"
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


async def _run(run_id: uuid.UUID | str) -> ConversationRun:
    async with TestSession() as db:
        run = await db.get(ConversationRun, uuid.UUID(str(run_id)))
    assert run is not None
    return run


async def _work(worker: Worker) -> None:
    assert await worker.run_once() == 1
    await worker.drain()


async def test_an_inbox_decision_is_recorded_here_and_resumed_by_the_worker(
    client: AsyncClient, db: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    seen = _executors(monkeypatch)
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
    assert job.payload["run_id"] == str(resumed.id) and seen["resume"] == []

    await _work(worker)

    [answer] = seen["resume"]
    assert answer["decisions"][1]["edited_action"]["args"]["key"] == "raw-secret"
    assert (await _run(resumed.id)).status == "completed"


async def test_the_worker_resumes_with_the_configuration_the_accepting_process_used(
    client: AsyncClient, db: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The path of the first run and the workflow step's rules are applied where the run
    starts, not only where the decision was recorded."""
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
