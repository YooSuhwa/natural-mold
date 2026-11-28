"""The legacy SSE chat routes when a run worker executes their run.

The route accepts the run with what the worker needs and answers with the frames the
worker commits. The reader side is gated in these tests until the worker is done: the
SQLite test database is one shared connection, so a reader and a writer cannot overlap.
The follower itself is exercised step by step in ``test_committed_follow.py``.
"""

from __future__ import annotations

import asyncio
import json
import uuid
from collections.abc import AsyncGenerator, Iterator
from pathlib import Path
from typing import Any
from unittest.mock import patch

import pytest
from httpx import AsyncClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.agent_runtime import event_names
from app.agent_runtime.message_utils import parse_msg_id
from app.agent_runtime.streaming import format_sse
from app.config import settings
from app.conversation_runs import site
from app.conversation_runs.site import RUN_JOB
from app.jobs import registry
from app.jobs.worker import Worker
from app.models.conversation_run import ConversationRun
from app.models.conversation_run_input import ConversationRunInput
from app.models.job import Job
from app.models.message_event import MessageEvent
from app.routers import chat_run_handoff
from app.services import conversation_run_queue_worker, conversation_run_worker
from tests.authz.g03_support import approval_payload, seed_conversation, seed_interrupted
from tests.conftest import TestSession
from tests.integration._seed import seed_conversation_with_agent
from tests.test_thread_branch import _CheckpointSlim, _FakeCheckpointer, _msg, _seed_agent_and_conv

_CHECKPOINTER = "app.agent_runtime.checkpointer.get_checkpointer"
APPROVE = {"decisions": [{"type": "approve"}, {"type": "approve"}]}


@pytest.fixture(autouse=True)
def _isolated(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    saved = dict(registry._TYPES)  # noqa: SLF001
    site.forget_workers()
    conversation_run_worker.reset_run_task_registry_for_tests(
        conversation_run_worker.RunTaskRegistry(worker_instance_id="this-process")
    )
    monkeypatch.setattr("app.services.conversation_stream_service.async_session", TestSession)
    monkeypatch.setattr("app.services.conversation_run_worker.async_session", TestSession)
    monkeypatch.setattr(settings, "chat_run_execution", "worker")

    def never(*_: Any, **__: Any) -> None:
        raise AssertionError("the accepting process must not execute a handed run")

    for module in ("conversation_messages", "conversation_branches"):
        monkeypatch.setattr(f"app.routers.{module}.execute_agent_stream", never)
    monkeypatch.setattr("app.routers.conversation_messages.resume_agent_stream", never)
    yield
    site.serve_runs(False)
    registry._TYPES.clear()  # noqa: SLF001
    registry._TYPES.update(saved)  # noqa: SLF001


async def _run_worker() -> Worker:
    worker = Worker(worker_id="runs-1", concurrency=2, maker=TestSession, types=(RUN_JOB,))
    await worker._beat_worker()  # noqa: SLF001 - what the worker loop does every poll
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


def _gate(monkeypatch: pytest.MonkeyPatch) -> tuple[asyncio.Event, asyncio.Event]:
    """``following``: the response began. ``release``: it may read what was committed."""
    following, release = asyncio.Event(), asyncio.Event()
    real = chat_run_handoff.committed_frames

    async def frames(*args: Any, **kwargs: Any) -> AsyncGenerator[str, None]:
        following.set()
        await release.wait()
        async for frame in real(*args, **kwargs):
            yield frame

    monkeypatch.setattr(chat_run_handoff, "committed_frames", frames)
    return following, release


async def _answered_by_worker(
    request: Any, worker: Worker, gate: tuple[asyncio.Event, asyncio.Event]
) -> Any:
    """Send ``request``; the worker runs the job; then the response reads the result."""
    following, release = gate
    sending = asyncio.create_task(request)
    done, _ = await asyncio.wait(
        {sending, asyncio.create_task(following.wait())},
        timeout=10,
        return_when=asyncio.FIRST_COMPLETED,
    )
    if sending in done:  # refused before any stream began
        return sending.result()
    assert await worker.run_once() == 1
    await worker.drain()
    release.set()
    return await asyncio.wait_for(sending, 10)


def _events(body: str) -> list[tuple[str, str]]:
    out: list[tuple[str, str]] = []
    for chunk in body.split("\n\n"):
        fields = {
            key.strip(): value.lstrip()
            for key, _, value in (line.partition(":") for line in chunk.splitlines())
            if key
        }
        if "event" in fields:
            out.append((fields["event"], fields.get("id", "")))
    return out


async def _job_and_input(run_id: str) -> tuple[Job, ConversationRunInput, ConversationRun]:
    async with TestSession() as db:
        job = await db.scalar(select(Job).where(Job.idempotency_key == run_id))
        stored = await db.scalar(
            select(ConversationRunInput).where(ConversationRunInput.run_id == uuid.UUID(run_id))
        )
        run = await db.get(ConversationRun, uuid.UUID(run_id))
    assert job is not None and stored is not None and run is not None
    return job, stored, run


def _expected(run_id: str) -> list[tuple[str, str]]:
    return [
        (event_names.MESSAGE_START, f"{run_id}-1"),
        (event_names.CONTENT_DELTA, f"{run_id}-2"),
        (event_names.MESSAGE_END, f"{run_id}-3"),
    ]


@pytest.mark.parametrize("with_attachment", [False, True])
async def test_a_sent_message_is_run_by_the_worker_and_answered_from_its_stored_events(
    client: AsyncClient, monkeypatch: pytest.MonkeyPatch, tmp_path: Path, with_attachment: bool
) -> None:
    seen, gate = _worker_executors(monkeypatch), _gate(monkeypatch)
    worker = await _run_worker()
    conversation_id = await seed_conversation_with_agent()

    attachment_ids = []
    if with_attachment:
        monkeypatch.setattr(settings, "upload_dir", str(tmp_path))
        upload = await client.post(
            "/api/uploads", files={"file": ("test.txt", b"attachment", "text/plain")}
        )
        assert upload.status_code == 201
        attachment_ids.append(upload.json()["id"])
    response = await _answered_by_worker(
        client.post(
            f"/api/conversations/{conversation_id}/messages",
            json={"content": "안녕", "attachments": [{"id": value} for value in attachment_ids]},
        ),
        worker,
        gate,
    )

    assert response.status_code == 200, response.text
    run_id = response.headers["x-run-id"]
    assert _events(response.text) == _expected(run_id)
    assert '"delta":"run answer"' in response.text
    # The worker ran the legacy executor with the message list the route always passed.
    [(_, payload)] = seen["run"]
    [message] = payload
    assert (message["role"], message["content"]) == ("user", "안녕")
    if with_attachment:
        [reference] = message["additional_kwargs"]["moldy_attachments"]
        assert reference["id"] == attachment_ids[0]
    job, stored, run = await _job_and_input(run_id)
    assert job.payload == {"run_id": run_id, "input_id": str(stored.id)}
    assert stored.attachment_ids == attachment_ids
    assert (run.status, (run.metadata_json or {}).get("protocol")) == ("completed", "sse")


async def test_a_new_conversation_started_with_a_message_is_handed_too(
    client: AsyncClient, db: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    seen, gate = _worker_executors(monkeypatch), _gate(monkeypatch)
    worker = await _run_worker()
    conversation = await seed_conversation(db)

    response = await _answered_by_worker(
        client.post(
            f"/api/agents/{conversation.agent_id}/conversations/start", json={"content": "시작"}
        ),
        worker,
        gate,
    )

    assert response.status_code == 200, response.text
    run_id = response.headers["x-run-id"]
    assert uuid.UUID(response.headers["x-conversation-id"]) != conversation.id
    assert _events(response.text) == _expected(run_id)
    assert seen["run"][0][1] == [{"role": "user", "content": "시작"}]


async def test_an_edit_is_forked_by_the_worker_from_the_stored_checkpoint(
    client: AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    seen, gate = _worker_executors(monkeypatch), _gate(monkeypatch)
    worker = await _run_worker()
    _agent_id, conversation_id = await _seed_agent_and_conv()
    first = _CheckpointSlim("ck0", None, [_msg("user", "u1", "처음")])
    second = _CheckpointSlim(
        "ck1", "ck0", [_msg("user", "u1", "처음"), _msg("ai", "a1", "답"), _msg("user", "u2", "둘")]
    )
    target = parse_msg_id("u2", conversation_id, 2)

    with patch(_CHECKPOINTER, return_value=_FakeCheckpointer([second, first])):
        response = await _answered_by_worker(
            client.post(
                f"/api/conversations/{conversation_id}/messages/edit",
                json={"message_id": str(target), "new_content": "고친 둘"},
            ),
            worker,
            gate,
        )

    assert response.status_code == 200, response.text
    run_id = response.headers["x-run-id"]
    assert _events(response.text) == _expected(run_id)
    [(cfg, forked)] = seen["run"]
    assert [message.content for message in forked["messages"].value][-1] == "고친 둘"
    job, stored, run = await _job_and_input(run_id)
    assert (stored.source, run.source, cfg.checkpoint_id) == ("edit", "edit", stored.checkpoint_id)
    assert "고친 둘" not in json.dumps([stored.input_payload, job.payload], ensure_ascii=False)


async def test_a_regeneration_keeps_its_guidance_when_the_worker_starts_it(
    client: AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    seen, gate = _worker_executors(monkeypatch), _gate(monkeypatch)
    worker = await _run_worker()
    _agent_id, conversation_id = await _seed_agent_and_conv()
    parent = _CheckpointSlim("ck0", None, [_msg("user", "u1", "정말 슬펐어")])
    leaf = _CheckpointSlim(
        "ck1", "ck0", [_msg("user", "u1", "정말 슬펐어"), _msg("ai", "a1", "응답1")]
    )

    with patch(_CHECKPOINTER, return_value=_FakeCheckpointer([leaf, parent])):
        response = await _answered_by_worker(
            client.post(f"/api/conversations/{conversation_id}/messages/regenerate", json={}),
            worker,
            gate,
        )

    assert response.status_code == 200, response.text
    assert _events(response.text) == _expected(response.headers["x-run-id"])
    [(cfg, forked)] = seen["run"]
    assert cfg.checkpoint_id == "ck0"
    assert "재생성 요청" in cfg.system_prompt and "응답1" in cfg.system_prompt
    assert [message.content for message in forked["messages"].value] == ["정말 슬펐어"]


async def test_a_resume_passes_the_decisions_on_as_they_were_submitted(
    client: AsyncClient, db: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    seen, gate = _worker_executors(monkeypatch), _gate(monkeypatch)
    worker = await _run_worker()
    conversation = await seed_conversation(db)
    parent_id = await seed_interrupted(db, conversation, approval_payload())

    response = await _answered_by_worker(
        client.post(f"/api/conversations/{conversation.id}/messages/resume", json=APPROVE),
        worker,
        gate,
    )

    assert response.status_code == 200, response.text
    run_id = response.headers["x-run-id"]
    assert _events(response.text) == _expected(run_id)
    assert seen["run"] == [] and seen["resume"][0][1] == APPROVE
    _job, stored, run = await _job_and_input(run_id)
    assert (stored.source, run.parent_run_id, run.status) == ("resume", parent_id, "completed")
    assert set(stored.input_payload) == set()  # discarded with the finished run


async def test_a_reattachment_follows_a_worker_run_from_the_last_received_event(
    client: AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    _worker_executors(monkeypatch)
    following, release = _gate(monkeypatch)
    worker = await _run_worker()
    conversation_id = await seed_conversation_with_agent()
    sending = asyncio.create_task(
        client.post(f"/api/conversations/{conversation_id}/messages", json={"content": "안녕"})
    )
    await asyncio.wait_for(following.wait(), 10)
    async with TestSession() as db:
        run = await db.scalar(
            select(ConversationRun).where(ConversationRun.conversation_id == conversation_id)
        )
    assert run is not None and run.status == "queued"
    following.clear()

    # Another API instance: the run is active, a worker holds it, nothing is in memory.
    attaching = asyncio.create_task(
        client.get(
            f"/api/conversations/{conversation_id}/stream",
            params={"run_id": str(run.id), "last_event_id": f"{run.id}-1"},
        )
    )
    await asyncio.wait_for(following.wait(), 10)
    assert await worker.run_once() == 1
    await worker.drain()
    release.set()
    attached, sent = await asyncio.wait_for(asyncio.gather(attaching, sending), 10)

    assert attached.status_code == 200, attached.text
    assert attached.headers["x-resume-mode"] == "live"
    assert _events(sent.text) == _expected(str(run.id))
    assert _events(attached.text) == _expected(str(run.id))[1:]  # nothing sent twice


async def test_without_a_run_worker_the_route_executes_and_streams_as_before(
    client: AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def local(_cfg: Any, _history: Any, **kwargs: Any) -> AsyncGenerator[str, None]:
        for event in _frames(kwargs["run_id"], "local"):
            kwargs["broker"].publish_nowait(event)
            yield format_sse(event["event"], event["data"], event_id=event["id"])

    monkeypatch.setattr("app.routers.conversation_messages.execute_agent_stream", local)
    conversation_id = await seed_conversation_with_agent()  # switched, but nobody serves

    response = await client.post(
        f"/api/conversations/{conversation_id}/messages", json={"content": "안녕"}
    )

    assert response.status_code == 200, response.text
    run_id = response.headers["x-run-id"]
    assert _events(response.text)[:2] == _expected(run_id)[:2]
    async with TestSession() as db:
        run = await db.get(ConversationRun, uuid.UUID(run_id))
        assert run is not None and (run.metadata_json or {}).get("protocol") == "sse"
        assert (await db.scalars(select(Job).where(Job.type == RUN_JOB))).all() == []


async def test_remote_api_run_can_be_reattached_before_its_first_flush(
    client: AsyncClient, db: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    conversation = await seed_conversation(db)
    run = ConversationRun(
        id=uuid.uuid4(),
        conversation_id=conversation.id,
        agent_id=conversation.agent_id,
        user_id=conversation.user_id,
        source="chat",
        status="running",
        is_active=True,
        worker_instance_id="another-api",
        metadata_json={"protocol": "sse"},
    )
    db.add(run)
    await db.commit()

    async def remote_frames(
        _conversation_id: uuid.UUID,
        run_id: uuid.UUID,
        _context: Any,
        after_id: str | None,
        **_: Any,
    ) -> AsyncGenerator[str, None]:
        assert run_id == run.id and after_id == "first-frame"
        yield format_sse("message_end", {"status": "completed"}, event_id="last-frame")

    monkeypatch.setattr(chat_run_handoff, "committed_frames", remote_frames)
    response = await client.get(
        f"/api/conversations/{conversation.id}/stream",
        params={"run_id": str(run.id)},
        headers={"Last-Event-ID": "first-frame"},
    )
    assert response.status_code == 200
    assert response.headers["x-resume-mode"] == "live"
    assert _events(response.text) == [("message_end", "last-frame")]


async def test_a_resume_of_a_namespaced_interrupt_follows_the_routes_own_rule(
    client: AsyncClient, db: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The legacy route names no namespace and accepts the only pending interrupt: the
    worker must not refuse what the route accepted."""
    seen, gate = _worker_executors(monkeypatch), _gate(monkeypatch)
    worker = await _run_worker()
    conversation = await seed_conversation(db)
    parent_id = await seed_interrupted(db, conversation, approval_payload(), iid="intr-sub")
    async with TestSession() as other:  # asked inside a subgraph, under another run interrupt ID
        record = await other.scalar(
            select(MessageEvent).where(MessageEvent.assistant_msg_id == str(parent_id))
        )
        parent = await other.get(ConversationRun, parent_id)
        assert record is not None and parent is not None
        record.events = [{**event, "namespace": ["tools:1"]} for event in record.events]
        parent.interrupt_id = "run-level-id"
        await other.commit()

    response = await _answered_by_worker(
        client.post(f"/api/conversations/{conversation.id}/messages/resume", json=APPROVE),
        worker,
        gate,
    )

    assert response.status_code == 200, response.text
    assert _events(response.text) == _expected(response.headers["x-run-id"])
    assert seen["resume"][0][1] == APPROVE
