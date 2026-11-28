"""A streaming Agent API call whose run a worker executes: the same frames, read from
what the worker stored.

The request's reads are gated until the worker is done (the SQLite test database is one
shared connection); the follower itself is covered step by step in
``test_committed_follow.py``.
"""

from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncGenerator, Iterator
from typing import Any

import pytest
from httpx import AsyncClient, Response
from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.agent_api import run_jobs
from app.agent_api.service import utc_now_naive
from app.config import settings
from app.conversation_runs import site
from app.conversation_runs.site import API_JOB
from app.jobs import registry
from app.jobs.worker import Worker
from app.models.agent_api import AgentApiKey, AgentApiRun
from app.models.conversation_run import ConversationRun
from app.models.job import Job, JobWorker
from app.models.message_event import MessageEvent
from tests.conftest import TestSession
from tests.test_agent_runtime_public_api import (
    _seed_deployed_agent_with_key as seed_deployed_agent_with_key,
)

pytestmark = pytest.mark.anyio
STREAM = "app.agent_api.runtime_service.execute_agent_stream"
MESSAGES = [{"role": "user", "content": "Hi"}]


@pytest.fixture(autouse=True)
def _worker_mode(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    saved = dict(registry._TYPES)  # noqa: SLF001
    site.forget_workers()
    monkeypatch.setattr(settings, "chat_run_execution", "worker")
    yield
    site.forget_workers()
    registry._TYPES.clear()  # noqa: SLF001
    registry._TYPES.update(saved)  # noqa: SLF001


async def _worker() -> Worker:
    worker = Worker(worker_id="runs-1", concurrency=2, maker=TestSession, types=(API_JOB,))
    await worker._beat_worker()  # noqa: SLF001 - what the worker loop does every poll
    site.forget_workers()
    return worker


def _chunk(event: str, **data: Any) -> str:
    return f"event: {event}\ndata: {json.dumps(data)}\n\n"


def _executor(monkeypatch: pytest.MonkeyPatch, *, fail: str | None = None) -> list[Any]:
    """The run's internal stream: two text frames, a tool frame, then success or ``fail``."""
    seen: list[Any] = []

    async def stream(_cfg: Any, messages: Any, **_: Any) -> AsyncGenerator[str, None]:
        seen.append(messages)
        yield _chunk("message_start", id="m-1")  # not a frame the adapters read
        yield _chunk("content_delta", content="Hel")
        yield _chunk("content_delta", content="lo")
        if fail is not None:
            raise RuntimeError(fail)
        yield _chunk("tool_call_start", name="search")

    monkeypatch.setattr(STREAM, stream)
    return seen


def _gate(monkeypatch: pytest.MonkeyPatch) -> tuple[asyncio.Event, asyncio.Event]:
    """``accepted``: the response began. ``release``: it may look for the worker's frames."""
    accepted, release = asyncio.Event(), asyncio.Event()
    real = run_jobs.open_stream

    async def open_stream(*args: Any, **kwargs: Any) -> Any:
        accepted.set()
        await release.wait()
        return await real(*args, **kwargs)

    monkeypatch.setattr(run_jobs, "open_stream", open_stream)
    return accepted, release


async def _post(client: AsyncClient, cleartext: str, path: str, body: dict[str, Any]) -> Response:
    return await client.post(path, headers={"Authorization": f"Bearer {cleartext}"}, json=body)


async def _streamed(
    request: Any, worker: Worker | None, gate: tuple[asyncio.Event, asyncio.Event]
) -> Response:
    accepted, release = gate
    sending = asyncio.create_task(request)
    await asyncio.wait_for(accepted.wait(), 10)
    if worker is not None:
        assert await worker.run_once() == 1
        await worker.drain()
    release.set()
    return await asyncio.wait_for(sending, 20)


def _frames(body: str) -> list[tuple[str, dict[str, Any]]]:
    frames: list[tuple[str, dict[str, Any]]] = []
    for block in body.strip().split("\n\n"):
        fields = dict(line.split(": ", 1) for line in block.splitlines() if ": " in line)
        frames.append((fields.get("event", ""), json.loads(fields["data"])))
    return frames


async def _run() -> AgentApiRun:
    async with TestSession() as db:
        return (await db.scalars(select(AgentApiRun))).one()


async def _job() -> Job:
    async with TestSession() as db:
        return (await db.scalars(select(Job).where(Job.type == API_JOB))).one()


async def test_a_worker_executes_the_stream_and_the_request_sends_the_same_frames(
    client: AsyncClient, db: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    _agent, deployment, _key, cleartext = await seed_deployed_agent_with_key(db)
    seen, gate = _executor(monkeypatch), _gate(monkeypatch)
    worker = await _worker()

    response = await _streamed(
        _post(
            client,
            cleartext,
            "/v1/runs/stream",
            {"agent_id": deployment.public_id, "input": {"messages": MESSAGES}},
        ),
        worker,
        gate,
    )

    assert response.status_code == 200, response.text
    run = await _run()
    frames = _frames(response.text)
    assert [name for name, _ in frames] == [
        "run_start",
        "message",
        "message",
        "tool_update",
        "run_end",
    ]
    assert frames[0][1]["run_id"] == run.public_id == frames[-1][1]["run_id"]
    assert [data["delta"] for name, data in frames if name == "message"] == ["Hel", "lo"]
    assert frames[3][1]["kind"] == "tool_call_start"
    # Executed once, by the worker, from the accepted run's own messages.
    assert seen == [MESSAGES]
    job = await _job()
    assert job.payload == {"api_run_id": str(run.id), "native": False}
    assert (job.state, run.status, run.error_code) == ("succeeded", "succeeded", None)
    async with TestSession() as other:
        trace = await other.scalar(
            select(MessageEvent).where(
                MessageEvent.assistant_msg_id == str(run.conversation_run_id)
            )
        )
        assert trace is not None and trace.status == "completed"


async def test_a_failing_stream_ends_with_the_error_frame_the_request_always_sent(
    client: AsyncClient, db: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    _agent, deployment, _key, cleartext = await seed_deployed_agent_with_key(db)
    _executor(monkeypatch, fail="the model went away")
    gate = _gate(monkeypatch)
    worker = await _worker()

    response = await _streamed(
        _post(
            client,
            cleartext,
            "/v1/runs/stream",
            {"agent_id": deployment.public_id, "input": {"messages": MESSAGES}},
        ),
        worker,
        gate,
    )

    assert response.status_code == 200, response.text
    frames = _frames(response.text)
    assert [name for name, _ in frames] == ["run_start", "message", "message", "error"]
    assert frames[-1][1] == {"message": "the model went away"}
    run = await _run()
    assert (run.status, run.error_code, run.error_message) == (
        "failed",
        "AGENT_API_STREAM_FAILED",
        "the model went away",
    )


async def test_an_openai_compatible_stream_keeps_its_chunks_and_its_closing_marker(
    client: AsyncClient, db: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    _agent, deployment, _key, cleartext = await seed_deployed_agent_with_key(db)
    seen, gate = _executor(monkeypatch), _gate(monkeypatch)
    worker = await _worker()

    response = await _streamed(
        _post(
            client,
            cleartext,
            "/v1/chat/completions",
            {"model": deployment.public_id, "messages": MESSAGES, "stream": True},
        ),
        worker,
        gate,
    )

    assert response.status_code == 200, response.text
    lines = [line.removeprefix("data: ") for line in response.text.strip().split("\n\n")]
    assert lines[-1] == "[DONE]"
    chunks = [json.loads(line) for line in lines[:-1]]
    assert [chunk["choices"][0]["delta"] for chunk in chunks] == [
        {"role": "assistant"},
        {"content": "Hel"},
        {"content": "lo"},
        {},
    ]
    assert chunks[-1]["choices"][0]["finish_reason"] == "stop"
    assert len(seen) == 1 and (await _run()).mode == "openai_stream"


async def test_a_key_revoked_before_the_worker_starts_ends_the_stream_with_an_error(
    client: AsyncClient, db: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    _agent, deployment, key, cleartext = await seed_deployed_agent_with_key(db)
    seen = _executor(monkeypatch)
    accepted, release = _gate(monkeypatch)
    worker = await _worker()
    sending = asyncio.create_task(
        _post(
            client,
            cleartext,
            "/v1/runs/stream",
            {"agent_id": deployment.public_id, "input": {"messages": MESSAGES}},
        )
    )
    await asyncio.wait_for(accepted.wait(), 10)
    async with TestSession() as other:
        stored = await other.get(AgentApiKey, key.id)
        assert stored is not None
        stored.revoked_at = utc_now_naive()
        await other.commit()

    assert await worker.run_once() == 1
    await worker.drain()
    release.set()
    response = await asyncio.wait_for(sending, 20)

    names = [name for name, _ in _frames(response.text)]
    assert names == ["run_start", "error"] and seen == []
    run = await _run()
    assert (run.status, run.error_code) == ("failed", "AGENT_API_STREAM_FAILED")


async def test_a_stream_nobody_can_take_is_taken_back_and_executed_by_the_request(
    client: AsyncClient, db: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    _agent, deployment, _key, cleartext = await seed_deployed_agent_with_key(db)
    seen = _executor(monkeypatch)
    accepted, release = _gate(monkeypatch)
    await _worker()
    sending = asyncio.create_task(
        _post(
            client,
            cleartext,
            "/v1/runs/stream",
            {"agent_id": deployment.public_id, "input": {"messages": MESSAGES}},
        )
    )
    await asyncio.wait_for(accepted.wait(), 10)
    async with TestSession() as other:  # the last run worker left before it claimed the job
        await other.execute(delete(JobWorker))
        await other.commit()
    site.forget_workers()

    release.set()
    response = await asyncio.wait_for(sending, 20)

    assert [name for name, _ in _frames(response.text)] == [
        "run_start",
        "message",
        "message",
        "tool_update",
        "run_end",
    ]
    assert len(seen) == 1
    assert ((await _job()).state, (await _run()).status) == ("canceled", "succeeded")


async def test_a_caller_that_goes_away_stops_the_run_its_worker_executes(
    client: AsyncClient, db: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    _agent, deployment, _key, cleartext = await seed_deployed_agent_with_key(db)
    await _worker()
    reading = asyncio.Event()

    async def started(_self: Any, _conversation_id: Any) -> bool:
        return True  # a worker took the job

    async def endless(*_: Any, **__: Any) -> AsyncGenerator[str, None]:
        reading.set()
        await asyncio.Event().wait()
        yield ""

    monkeypatch.setattr(run_jobs.Handoff, "started", started)
    monkeypatch.setattr(run_jobs, "stored_stream", endless)
    sending = asyncio.create_task(
        _post(
            client,
            cleartext,
            "/v1/runs/stream",
            {"agent_id": deployment.public_id, "input": {"messages": MESSAGES}},
        )
    )
    await asyncio.wait_for(reading.wait(), 10)

    sending.cancel()  # the connection is gone before the stream ended
    with pytest.raises(asyncio.CancelledError):
        await sending
    await asyncio.sleep(0.2)

    run = await _run()
    async with TestSession() as other:
        execution = await other.get(ConversationRun, run.conversation_run_id)
    assert execution is not None and execution.cancel_requested_at is not None
