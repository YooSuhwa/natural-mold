"""A streaming Agent API call whose run a worker executes: the same frames, read from
what the worker stored.

The request's reads are gated until the worker is done; the follower itself is covered
step by step in ``test_committed_follow.py``.
"""

from __future__ import annotations

import asyncio
import json
import uuid
from collections.abc import AsyncGenerator, Iterator
from types import SimpleNamespace
from typing import Any

import httpx2
import openai
import pytest
from httpx import AsyncClient, Response
from sqlalchemy import delete, select
from sqlalchemy.exc import OperationalError
from sqlalchemy.ext.asyncio import AsyncSession

from app.agent_api import run_jobs
from app.agent_api.service import utc_now_naive
from app.agent_runtime.runtime.model_response_content import OutputLimitError
from app.agent_runtime.streaming import stream_agent_response
from app.config import settings
from app.conversation_runs import site
from app.conversation_runs.site import API_JOB
from app.exceptions import AppError
from app.jobs import registry
from app.jobs.worker import Worker
from app.models.agent_api import AgentApiKey, AgentApiRun, AgentDeployment
from app.models.conversation_run import ConversationRun
from app.models.job import Job, JobWorker
from app.models.message_event import MessageEvent
from app.services import trace_storage
from tests.authz.g03_support import seed_conversation
from tests.conftest import TestSession
from tests.test_agent_runtime_public_api import (
    _seed_deployed_agent_with_key as seed_deployed_agent_with_key,
)

pytestmark = [pytest.mark.anyio, pytest.mark.usefixtures("legacy_run_executor")]
STREAM = "app.agent_api.runtime_service.execute_agent_stream"
MESSAGES = [{"role": "user", "content": "Hi"}]


@pytest.fixture(autouse=True)
def _worker_mode(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    saved = dict(registry._TYPES)
    site.forget_workers()
    monkeypatch.setattr(settings, "chat_run_execution", "worker")
    yield
    site.forget_workers()
    registry._TYPES.clear()
    registry._TYPES.update(saved)


async def _worker() -> Worker:
    worker = Worker(worker_id="runs-1", concurrency=2, maker=TestSession, types=(API_JOB,))
    await worker._beat_worker()
    site.forget_workers()
    return worker


def _chunk(event: str, **data: Any) -> str:
    return f"event: {event}\ndata: {json.dumps(data)}\n\n"


def _executor(monkeypatch: pytest.MonkeyPatch, *, fail: str | None = None) -> list[Any]:
    """The run's internal stream: two text frames, a tool frame, then success or ``fail``."""
    seen: list[Any] = []

    async def stream(_cfg: Any, messages: Any, **_: Any) -> AsyncGenerator[str, None]:
        seen.append(messages)
        yield _chunk("message_start", id="m-1")
        yield _chunk("content_delta", content="Hel")
        yield _chunk("content_delta", content="lo")
        if fail is not None:
            raise RuntimeError(fail)
        yield _chunk("tool_call_start", name="search")

    monkeypatch.setattr(STREAM, stream)
    return seen


def _gate(monkeypatch: pytest.MonkeyPatch) -> tuple[asyncio.Event, asyncio.Event]:
    """``accepted``: the response began and asks for the run's first frame. ``release``:
    it may look for the worker and its frames."""
    accepted, release = asyncio.Event(), asyncio.Event()
    real = run_jobs.Handoff.started

    async def started(self: run_jobs.Handoff, conversation_id: Any) -> bool:
        accepted.set()
        await release.wait()
        return await real(self, conversation_id)

    monkeypatch.setattr(run_jobs.Handoff, "started", started)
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


async def test_a_failing_stream_ends_with_a_public_error_frame_and_logs_the_cause(
    client: AsyncClient,
    db: AsyncSession,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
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
    assert frames[-1][1] == {"message": "Agent run failed"}
    assert "the model went away" in caplog.text
    run = await _run()
    assert (run.status, run.error_code, run.error_message) == (
        "failed",
        "AGENT_API_STREAM_FAILED",
        "Agent run failed",
    )


@pytest.mark.parametrize(
    ("error", "message"),
    [
        (OutputLimitError(), str(OutputLimitError())),
        (AppError("quota_exceeded", "사용 한도에 도달했습니다", 429), "사용 한도에 도달했습니다"),
        (
            openai.APITimeoutError(httpx2.Request("POST", "http://internal.example.test/v1")),
            "모델 서버가 제때 응답하지 않았습니다. 잠시 후 다시 시도해 주세요.",
        ),
        (
            RuntimeError("http://internal.example.test refused"),
            "응답 생성 중 오류가 발생했습니다.",
        ),
    ],
    ids=lambda value: type(value).__name__ if isinstance(value, Exception) else "",
)
async def test_a_failure_inside_the_agent_stream_tells_the_caller_what_happened(
    client: AsyncClient,
    db: AsyncSession,
    monkeypatch: pytest.MonkeyPatch,
    error: Exception,
    message: str,
) -> None:
    class FailingAgent:
        async def astream(self, *_: Any, **__: Any) -> AsyncGenerator[Any, None]:
            raise error
            yield

        async def aget_state(self, *_: Any) -> SimpleNamespace:
            return SimpleNamespace(tasks=[])

    def stream(
        _cfg: Any, _messages: Any, *, run_id: str, error_sink: list[Any], **_: Any
    ) -> AsyncGenerator[str, None]:
        config = {"configurable": {"thread_id": "failing"}}
        return stream_agent_response(
            FailingAgent(), [], config, error_sink=error_sink, run_id=run_id
        )

    _agent, deployment, _key, cleartext = await seed_deployed_agent_with_key(db)
    monkeypatch.setattr(STREAM, stream)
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

    assert _frames(response.text)[-1] == ("error", {"message": message})
    run = await _run()
    assert (run.status, run.error_message) == ("failed", message)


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


@pytest.mark.parametrize("worker_finished", [False, True])
async def test_disabling_streaming_is_honored_by_the_worker_and_its_reader(
    client: AsyncClient, db: AsyncSession, monkeypatch: pytest.MonkeyPatch, worker_finished: bool
) -> None:
    _agent, deployment, _key, cleartext = await seed_deployed_agent_with_key(db)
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
    if worker_finished:
        assert await worker.run_once() == 1
        await worker.drain()
    async with TestSession() as admin:
        deployed = await admin.get(AgentDeployment, deployment.id)
        assert deployed is not None
        deployed.allow_streaming = False
        await admin.commit()
    if not worker_finished:
        assert await worker.run_once() == 1
        await worker.drain()
    release.set()
    response = await asyncio.wait_for(sending, 20)
    assert [name for name, _ in _frames(response.text)] == ["run_start", "error"]
    assert len(seen) == int(worker_finished)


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
    async with TestSession() as other:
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


async def _execution(run: AgentApiRun) -> ConversationRun:
    async with TestSession() as other:
        execution = await other.get(ConversationRun, run.conversation_run_id)
    assert execution is not None
    return execution


async def test_a_caller_that_goes_away_stops_the_run_its_worker_executes(
    client: AsyncClient, db: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    _agent, deployment, _key, cleartext = await seed_deployed_agent_with_key(db)
    await _worker()
    reading = asyncio.Event()

    async def started(_self: Any, _conversation_id: Any) -> bool:
        return True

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

    sending.cancel()
    with pytest.raises(asyncio.CancelledError):
        await sending
    await asyncio.sleep(0.2)

    assert (await _execution(await _run())).cancel_requested_at is not None


async def test_a_caller_that_goes_away_while_no_worker_has_taken_the_run_stops_it_too(
    client: AsyncClient, db: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    _agent, deployment, _key, cleartext = await seed_deployed_agent_with_key(db)
    seen = _executor(monkeypatch)
    accepted, _release = _gate(monkeypatch)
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

    sending.cancel()
    with pytest.raises(asyncio.CancelledError):
        await sending
    await asyncio.sleep(0.2)

    assert (await _execution(await _run())).cancel_requested_at is not None
    await worker.run_once()
    await worker.drain()
    assert seen == []


async def test_a_lost_worker_ends_the_stream_with_an_error_not_with_a_normal_end(
    client: AsyncClient, db: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The stale sweep finalizes the trace as failed: that is not the worker's closing frame."""
    _agent, deployment, _key, cleartext = await seed_deployed_agent_with_key(db)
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
    run = await _run()
    async with TestSession() as other:
        job = await other.scalar(select(Job).where(Job.type == API_JOB))
        execution = await other.get(ConversationRun, run.conversation_run_id)
        assert job is not None and execution is not None and run.conversation_id is not None
        job.state = "running"
        trace = str(execution.id)
        await trace_storage.append_events(
            other,
            conversation_id=run.conversation_id,
            assistant_msg_id=trace,
            events_chunk=[
                {"id": f"{trace}-1-1", "event": "run_started", "data": {}},
                {"id": f"{trace}-1-2", "event": "content_delta", "data": {"content": "Hel"}},
            ],
        )
        await trace_storage.finalize_turn(other, assistant_msg_id=trace, status="failed")
        execution.status, execution.is_active = "stale", False
        await other.commit()

    release.set()
    response = await asyncio.wait_for(sending, 20)

    frames = _frames(response.text)
    assert [name for name, _ in frames] == ["run_start", "message", "error"]
    assert frames[-1][1] == {"message": "Agent run failed"}


@pytest.mark.parametrize("lost_ack", [False, True])
async def test_frames_are_stored_while_the_run_goes_on_and_survive_a_failed_flush(
    db: AsyncSession, monkeypatch: pytest.MonkeyPatch, lost_ack: bool
) -> None:
    from app.jobs.context import JobContext

    conversation = await seed_conversation(db)
    trace = str(uuid.uuid4())

    async def progress(_percent: int, _note: str | None) -> None:
        return None

    context = JobContext(
        job_id=uuid.uuid4(),
        tenant_id=conversation.tenant_id,
        org_id=conversation.org_id,
        actor_id=conversation.user_id,
        type=API_JOB,
        attempt=2,
        payload={},
        session=TestSession,
        _progress=progress,
    )
    db.add(
        Job(
            id=context.job_id,
            type=API_JOB,
            tenant_id=context.tenant_id,
            org_id=context.org_id,
            state="running",
            attempts=context.attempt,
            run_after=utc_now_naive(),
        )
    )
    await db.commit()
    monkeypatch.setattr(run_jobs, "_FLUSH_SECONDS", 0.05)
    monkeypatch.setattr(run_jobs, "_FLUSH_EVENTS", 3)
    frames = run_jobs._Frames(context, conversation.id, trace)

    async def stored() -> list[str]:
        async with TestSession() as other:
            record = await trace_storage.get_trace_by_msg_id(other, trace)
        return [] if record is None else [event["event"] for event in record.events]

    await frames.start()
    assert await stored() == ["run_started"]
    await frames.add(_chunk("content_delta", content="a"))
    assert await stored() == ["run_started", "content_delta"]

    real, failing = trace_storage.append_events, True

    async def append(db: AsyncSession, **kwargs: Any) -> Any:
        if failing:
            if lost_ack:
                await real(db, **kwargs)
                await db.commit()
            raise OperationalError("insert", {}, Exception("connection lost"))
        return await real(db, **kwargs)

    monkeypatch.setattr(trace_storage, "append_events", append)
    await frames.add(_chunk("content_delta", content="b"))
    await asyncio.sleep(0.15)
    assert len(await stored()) == (3 if lost_ack else 2)
    failing = False
    await frames.add(_chunk("message_start", id="ignored"))
    await frames.add(_chunk("content_delta", content="c"))
    await frames.add(_chunk("content_delta", content="d"))

    assert await stored() == ["run_started"] + ["content_delta"] * 4
    await frames.end(db)
    await db.commit()
    async with TestSession() as other:
        record = await trace_storage.get_trace_by_msg_id(other, trace)
    assert record is not None and record.status == "completed"
    assert [event["event"] for event in record.events][-1] == "run_finished"
    assert [event["data"].get("content") for event in record.events[1:5]] == ["a", "b", "c", "d"]
    assert all(event["id"].startswith(f"{trace}-2-") for event in record.events)


@pytest.mark.parametrize("cancel_after_commit", [False, True])
async def test_worker_commits_the_stream_tail_with_the_successful_run(
    client: AsyncClient,
    db: AsyncSession,
    monkeypatch: pytest.MonkeyPatch,
    cancel_after_commit: bool,
) -> None:
    from datetime import date
    from decimal import Decimal

    from app.agent_api import runtime_service
    from app.models.daily_spend_agent import DailySpendAgent
    from app.models.daily_spend_model import DailySpendModel
    from app.models.daily_spend_user import DailySpendUser
    from app.services import agent_execution_runtime
    from app.services.agent_execution_lifecycle import OwnedRuntime, TerminalOutcome
    from app.services.spend_writer import SpendEntry, spend_queue

    agent, deployment, _key, cleartext = await seed_deployed_agent_with_key(db)
    charge = SpendEntry(
        date.today(),
        agent.user_id,
        3,
        2,
        Decimal(0),
        agent_id=agent.id,
        model_id=agent.model_id,
        org_id=agent.org_id,
        tenant_id=agent.tenant_id,
    )
    _executor(monkeypatch)
    stream = runtime_service.execute_agent_stream

    async def billed(*args: Any, **kwargs: Any) -> AsyncGenerator[str, None]:
        async for chunk in stream(*args, **kwargs):
            yield chunk
        await spend_queue.add(charge)

    monkeypatch.setattr(runtime_service, "execute_agent_stream", billed)
    finish = agent_execution_runtime.finish
    at_commit: list[tuple[str, str | None, list[str]]] = []

    async def observe(runtime: OwnedRuntime, outcome: TerminalOutcome) -> bool:
        result = await finish(runtime, outcome)
        if outcome == "completed":
            async with TestSession() as reader:
                run = (await reader.scalars(select(AgentApiRun))).one()
                trace = await trace_storage.get_trace_by_msg_id(reader, str(runtime.request.run_id))
                assert trace is not None and run.finished_at is not None
                for axis in (DailySpendUser, DailySpendAgent, DailySpendModel):
                    assert (
                        await reader.execute(
                            select(axis.request_count, axis.total_tokens_in, axis.total_tokens_out)
                        )
                    ).one() == (1, 3, 2)
                at_commit.append((run.status, trace.status, [e["event"] for e in trace.events]))
            if cancel_after_commit:
                raise asyncio.CancelledError
        return result

    monkeypatch.setattr(agent_execution_runtime, "finish", observe)
    response = await _streamed(
        _post(
            client,
            cleartext,
            "/v1/runs/stream",
            {"agent_id": deployment.public_id, "input": {"messages": MESSAGES}},
        ),
        await _worker(),
        _gate(monkeypatch),
    )
    assert response.status_code == 200
    assert _frames(response.text)[-1][0] == "run_end"
    async with TestSession() as reader:
        assert await reader.scalar(select(DailySpendUser.request_count)) == 1
        trace = (await reader.scalars(select(MessageEvent))).one()
        assert trace.status == "completed"
    assert at_commit == [
        (
            "succeeded",
            "completed",
            ["run_started", "content_delta", "content_delta", "tool_call_start", "run_finished"],
        )
    ]


async def test_a_reclaimed_started_stream_ends_without_dispatching_again(
    client: AsyncClient, db: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    from datetime import timedelta

    from app.jobs import service
    from app.services.conversation_run_state import transition_run

    _agent, deployment, _key, cleartext = await seed_deployed_agent_with_key(db)
    seen = _executor(monkeypatch)
    worker = await _worker()
    accepted, release = _gate(monkeypatch)
    request = asyncio.create_task(
        _post(
            client,
            cleartext,
            "/v1/runs/stream",
            {"agent_id": deployment.public_id, "input": {"messages": MESSAGES}},
        )
    )
    await asyncio.wait_for(accepted.wait(), 10)
    async with TestSession() as owner:
        claim = await service.claim(owner, worker_id="lost", types=(API_JOB,), lease={API_JOB: 30})
        assert claim is not None
        execution = (await owner.scalars(select(ConversationRun))).one()
        await transition_run(owner, execution, "running", worker_instance_id="lost-instance")
        job = await owner.get(Job, claim.job_id)
        assert job is not None
        job.lease_until = service.now() - timedelta(seconds=1)
        await owner.commit()

    assert await worker.run_once() == 1
    await worker.drain()
    release.set()
    response = await asyncio.wait_for(request, 10)
    assert [name for name, _ in _frames(response.text)] == ["run_start", "error"]
    assert seen == []
    run = await _run()
    assert (run.status, run.error_code, (await _execution(run)).status) == (
        "failed",
        "AGENT_API_STREAM_FAILED",
        "stale",
    )
    assert run.finished_at is not None
    assert (await _job()).attempts == 2


async def test_a_handed_stream_validates_at_admission_and_reauthorizes_on_the_worker(
    client: AsyncClient, db: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The request validates the configuration before accepting. The worker reads the key once,
    authorizes the deployment once and builds the configuration from that decision."""
    from app.agent_api import access, dependencies, runtime_service

    _agent, deployment, _key, cleartext = await seed_deployed_agent_with_key(db)
    _executor(monkeypatch)
    gate = _gate(monkeypatch)
    worker = await _worker()
    builds: list[bool] = []
    real_build = runtime_service.build_config_for_run

    async def build(*args: Any, **kwargs: Any) -> Any:
        builds.append(kwargs.get("authorized") is not None)
        return await real_build(*args, **kwargs)

    monkeypatch.setattr(runtime_service, "build_config_for_run", build)
    accepted, release = gate
    sending = asyncio.create_task(
        _post(
            client,
            cleartext,
            "/v1/runs/stream",
            {"agent_id": deployment.public_id, "input": {"messages": MESSAGES}},
        )
    )
    await asyncio.wait_for(accepted.wait(), 10)
    assert builds == [False]

    refreshed: list[str] = []
    real_refresh = dependencies.refresh_api_key_principal

    async def refresh(*args: Any, **kwargs: Any) -> Any:
        refreshed.append("refresh")
        return await real_refresh(*args, **kwargs)

    monkeypatch.setattr(access, "refresh_api_key_principal", refresh)
    assert await worker.run_once() == 1
    await worker.drain()
    worker_refreshes = list(refreshed)
    release.set()
    response = await asyncio.wait_for(sending, 20)

    assert response.status_code == 200, response.text
    assert [name for name, _ in _frames(response.text)][-1] == "run_end"
    assert builds == [False, True]
    assert worker_refreshes == []


@pytest.mark.parametrize("path", ["/v1/runs/stream", "/v1/chat/completions"])
async def test_unconfigurable_worker_stream_returns_an_http_error(
    client: AsyncClient, db: AsyncSession, monkeypatch: pytest.MonkeyPatch, path: str
) -> None:
    from app.agent_api import runtime_service
    from app.exceptions import AppError

    _agent, deployment, _key, cleartext = await seed_deployed_agent_with_key(db)
    await _worker()

    async def unconfigurable(*_: Any, **__: Any) -> Any:
        raise AppError("MODEL_CREDENTIAL_MISSING", "model credential is missing", 409)

    monkeypatch.setattr(runtime_service, "build_config_for_run", unconfigurable)
    payload = (
        {"agent_id": deployment.public_id, "input": {"messages": MESSAGES}}
        if path == "/v1/runs/stream"
        else {"model": deployment.public_id, "messages": MESSAGES, "stream": True}
    )
    response = await _post(client, cleartext, path, payload)
    assert response.status_code == 409, response.text
    assert "model credential is missing" in response.text
    async with TestSession() as other:
        assert await other.scalar(select(AgentApiRun)) is None
        assert await other.scalar(select(Job).where(Job.type == API_JOB)) is None


async def test_a_handed_stream_is_refused_before_acceptance_when_it_may_not_run(
    client: AsyncClient, db: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    from app.authz.error_codes import agent_archived
    from app.services import chat_service

    _agent, deployment, _key, cleartext = await seed_deployed_agent_with_key(db)
    await _worker()
    checked: list[uuid.UUID] = []

    async def refuse(_db: Any, conversation_id: uuid.UUID, _context: Any) -> uuid.UUID:
        checked.append(conversation_id)
        raise agent_archived()

    monkeypatch.setattr(chat_service, "require_executable_conversation", refuse)

    response = await _post(
        client,
        cleartext,
        "/v1/runs/stream",
        {"agent_id": deployment.public_id, "input": {"messages": MESSAGES}},
    )

    assert response.status_code == agent_archived().status
    assert len(checked) == 1
    async with TestSession() as other:
        assert (await other.scalars(select(AgentApiRun))).all() == []
        assert (await other.scalars(select(Job).where(Job.type == API_JOB))).all() == []
