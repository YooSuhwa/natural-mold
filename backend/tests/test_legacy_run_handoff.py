"""Drain commands persisted by chat servers that preceded the AG-UI cutover."""

from __future__ import annotations

import json
import uuid
from collections.abc import AsyncGenerator, Iterator
from typing import Any, Literal

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.agent_runtime import checkpointer, event_names
from app.agent_runtime.streaming import format_sse
from app.config import settings
from app.conversation_runs import site
from app.conversation_runs.commands import LEGACY_METADATA, store_fork, store_respond
from app.conversation_runs.inbox import StartedInput, admit_inbox_post
from app.conversation_runs.jobs import enqueue_stored_run
from app.conversation_runs.site import RUN_JOB
from app.jobs import registry
from app.jobs.worker import Worker
from app.models.conversation_run import ConversationRun
from app.models.conversation_run_input import ConversationRunInput, JsonValue
from app.models.job import Job
from app.services import conversation_run_queue_worker, conversation_run_worker, trace_storage
from app.services.conversation_run_creation import create_run
from tests.authz.g03_support import approval_payload, seed_conversation, seed_interrupted
from tests.authz.unit_scope_fixture import unit_context
from tests.conftest import TEST_USER_ID, TestSession
from tests.test_thread_branch import _CheckpointSlim, _FakeCheckpointer, _msg


@pytest.fixture(autouse=True)
def _isolated(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    saved = dict(registry._TYPES)
    site.forget_workers()
    conversation_run_worker.reset_run_task_registry_for_tests(
        conversation_run_worker.RunTaskRegistry(worker_instance_id="this-process")
    )
    monkeypatch.setattr("app.services.conversation_stream_service.async_session", TestSession)
    monkeypatch.setattr("app.services.conversation_run_worker.async_session", TestSession)
    monkeypatch.setattr(settings, "chat_run_execution", "worker")

    yield
    site.serve_runs(False)
    registry._TYPES.clear()
    registry._TYPES.update(saved)


async def _run_worker() -> Worker:
    worker = Worker(worker_id="runs-1", concurrency=2, maker=TestSession, types=(RUN_JOB,))
    await worker._beat_worker()
    site.forget_workers()
    return worker


def _frames(run_id: str, text: str) -> list[dict[str, Any]]:
    return [
        {"id": f"{run_id}-1", "event": event_names.MESSAGE_START, "data": {"id": run_id}},
        {"id": f"{run_id}-2", "event": event_names.CONTENT_DELTA, "data": {"delta": text}},
        {
            "id": f"{run_id}-3",
            "event": event_names.MESSAGE_END,
            "data": {"content": text, "usage": {}, "status": "completed"},
        },
    ]


def _worker_executors(monkeypatch: pytest.MonkeyPatch) -> dict[str, list[Any]]:
    """The legacy executors of the worker: they store what they emit, like the real ones."""
    seen: dict[str, list[Any]] = {"run": [], "resume": []}

    def storing(kind: str) -> Any:
        async def executor(cfg: Any, payload: Any, **kwargs: Any) -> AsyncGenerator[str, None]:
            seen[kind].append((cfg, payload))
            for event in _frames(kwargs["run_id"], f"{kind} answer"):
                kwargs["broker"].publish_nowait(event)
                kwargs["trace_sink"].append(event)
                await kwargs["persist_callback"]([event])
                yield format_sse(event["event"], event["data"], event_id=event["id"])

        return executor

    monkeypatch.setattr(conversation_run_queue_worker, "execute_agent_stream", storing("run"))
    monkeypatch.setattr(conversation_run_queue_worker, "resume_agent_stream", storing("resume"))
    return seen


async def _job_and_input(run_id: str) -> tuple[Job, ConversationRunInput, ConversationRun]:
    async with TestSession() as db:
        job = await db.scalar(select(Job).where(Job.idempotency_key == run_id))
        stored = await db.scalar(
            select(ConversationRunInput).where(ConversationRunInput.run_id == uuid.UUID(run_id))
        )
        run = await db.get(ConversationRun, uuid.UUID(run_id))
    assert job is not None and stored is not None and run is not None
    return job, stored, run


@pytest.mark.parametrize("source", ["chat", "edit", "regenerate", "resume"])
async def test_legacy_input_waiting_at_cutover_is_processed_by_the_worker(
    db: AsyncSession,
    monkeypatch: pytest.MonkeyPatch,
    source: Literal["chat", "edit", "regenerate", "resume"],
) -> None:
    seen = _worker_executors(monkeypatch)
    worker = await _run_worker()
    conversation = await seed_conversation(db)
    assert conversation.agent_id is not None
    scope = unit_context(TEST_USER_ID)
    decisions = {"decisions": [{"type": "approve"}, {"type": "approve"}]}
    parent_id = None
    interrupt_id = None
    if source == "resume":
        interrupt_id = "stored-approval"
        parent_id = await seed_interrupted(db, conversation, approval_payload(), iid=interrupt_id)
    run = await create_run(
        db,
        conversation_id=conversation.id,
        agent_id=conversation.agent_id,
        context=scope,
        source=source,
        input_preview=None,
        parent_run_id=parent_id,
        interrupt_id=interrupt_id,
        metadata=LEGACY_METADATA,
    )
    if source == "resume":
        await store_respond(
            db, scope, run, params={"interrupt_id": interrupt_id, "response": decisions}
        )
    elif source == "chat":
        await admit_inbox_post(
            db,
            StartedInput(
                run=run,
                context=scope,
                client_request_id=f"run:{run.id}",
                input_payload={"messages": [{"role": "user", "content": "새 요청"}]},
                attachment_ids=[],
            ),
        )
    else:
        checkpoint = _CheckpointSlim("ck0", None, [_msg("user", "u1", "첫 요청")])
        monkeypatch.setattr(
            checkpointer, "get_checkpointer", lambda: _FakeCheckpointer([checkpoint])
        )
        messages: list[JsonValue] = []
        if source == "edit":
            messages.append({"role": "user", "content": "고친 요청"})
        await store_fork(
            db,
            scope,
            run,
            input_payload={"messages": messages},
            checkpoint_id="ck0",
            previous_answer="이전 답변" if source == "regenerate" else None,
        )
    await enqueue_stored_run(db, scope, run.id)
    await db.commit()
    run_id = str(run.id)
    job, queued, _ = await _job_and_input(run_id)
    assert job.payload == {"run_id": run_id, "input_id": str(queued.id)}
    if source in ("edit", "regenerate", "resume"):
        assert set(queued.input_payload) == {"sealed"}
        assert "고친 요청" not in json.dumps(queued.input_payload, ensure_ascii=False)

    assert await worker.run_once() == 1
    await worker.drain()

    kind = "resume" if source == "resume" else "run"
    [(cfg, payload)] = seen[kind]
    assert not seen["run" if kind == "resume" else "resume"]
    if source == "chat":
        assert payload == [{"role": "user", "content": "새 요청"}]
    elif source == "resume":
        assert payload == decisions
    else:
        assert cfg.checkpoint_id == "ck0"
        expected = ["첫 요청", "고친 요청"] if source == "edit" else ["첫 요청"]
        assert [message.content for message in payload["messages"].value] == expected
        if source == "regenerate":
            assert "재생성 요청" not in cfg.system_prompt
            assert cfg.regeneration_note.startswith("## 재생성 요청")
            assert cfg.regeneration_note.endswith("이전 답변")
            assert cfg.regenerated_question == payload["messages"].value[-1].id
    _, queued, persisted = await _job_and_input(run_id)
    assert persisted.status == "completed"
    assert persisted.metadata_json is not None and persisted.metadata_json["protocol"] == "sse"
    if source in ("edit", "regenerate", "resume"):
        assert queued.input_payload == {}
    record = await trace_storage.get_trace_by_msg_id(db, run_id)
    assert record is not None
    assert [event["event"] for event in await trace_storage.load_events(db, record)] == [
        event_names.MESSAGE_START,
        event_names.CONTENT_DELTA,
        event_names.MESSAGE_END,
    ]
