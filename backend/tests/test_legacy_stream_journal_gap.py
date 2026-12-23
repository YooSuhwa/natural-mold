import asyncio
from contextlib import aclosing
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest
from langchain_core.messages import AIMessageChunk
from sqlalchemy import select

from app.agent_runtime import journal_continuity, streaming
from app.agent_runtime.event_broker import EventBroker
from app.agent_runtime.journal_continuity import committed_journal_scope
from app.models.message_event import MessageEventChunk
from app.services import trace_storage
from tests.conftest import TestSession
from tests.test_trace_storage_partial import _seed_conversation


@pytest.fixture(autouse=True)
def _ordinary_run_flushes_after_a_minute(monkeypatch: pytest.MonkeyPatch) -> None:
    """A flush within the time a test waits then comes from the commit interval."""
    monkeypatch.setattr(streaming, "_FLUSH_INTERVAL_SECONDS", 60)


def _four_token_agent() -> MagicMock:
    agent = MagicMock()
    agent.astream.return_value.__aiter__.return_value = [
        (AIMessageChunk(content=token), {}) for token in "abcd"
    ]
    agent.aget_state = AsyncMock(return_value=MagicMock(tasks=[]))
    return agent


@pytest.mark.asyncio
@pytest.mark.parametrize("retry_limit", [2, 6])
async def test_legacy_retry_marks_only_the_first_retained_journal_frame(
    monkeypatch: pytest.MonkeyPatch, retry_limit: int
) -> None:
    monkeypatch.setattr(streaming, "_FLUSH_BATCH_SIZE", 1)
    monkeypatch.setattr(streaming, "_MAX_RETRY_BUFFER_EVENTS", retry_limit)
    broker = EventBroker("legacy-retry")
    conversation_id = await _seed_conversation()
    trace: list[dict[str, Any]] = []
    persisted: list[dict[str, Any]] = []
    attempted = asyncio.Event()
    recovered = False

    async def fail_partial_flush(chunk: list[dict[str, Any]]) -> None:
        if not recovered:
            attempted.set()
            raise RuntimeError("partial flush unavailable")
        async with TestSession() as db:
            await trace_storage.append_events(
                db,
                conversation_id=conversation_id,
                assistant_msg_id=broker.run_id,
                events_chunk=chunk,
            )
            await db.commit()
        persisted.extend(chunk)

    wire: list[str] = []
    async for frame in streaming.stream_agent_response(
        _four_token_agent(),
        [],
        {},
        run_id=broker.run_id,
        broker=broker,
        trace_sink=trace,
        persist_callback=fail_partial_flush,
    ):
        wire.append(frame)
        await asyncio.wait_for(attempted.wait(), timeout=2)
        attempted.clear()
        if trace[-1]["event"] == "message_end":
            recovered = True

    assert [event["id"] for event in trace] == [f"legacy-retry-{i}" for i in range(1, 7)]
    assert all(event.keys() == {"id", "event", "data"} for event in trace)
    assert [event async for event in broker.subscribe()] == trace
    assert wire == [
        streaming.format_sse(event["event"], event["data"], event_id=event["id"]) for event in trace
    ]
    expected = trace[-retry_limit:]
    if retry_limit < len(trace):
        expected[0] = {**expected[0], "_moldy_journal_gap_before": True}
    assert persisted == expected
    async with TestSession() as db:
        stored = (
            await db.scalars(
                select(MessageEventChunk).where(MessageEventChunk.assistant_msg_id == broker.run_id)
            )
        ).one()
        assert (stored.seq_start, stored.seq_end) == ((2, 3) if retry_limit == 2 else (1, 6))
        assert stored.events == trace[-retry_limit:]


@pytest.mark.asyncio
@pytest.mark.parametrize("prefix_lost", [False, True])
async def test_delayed_legacy_flush_preserves_persisted_order(
    monkeypatch: pytest.MonkeyPatch, prefix_lost: bool
) -> None:
    monkeypatch.setattr(streaming, "_FLUSH_BATCH_SIZE", 1)
    monkeypatch.setattr(streaming, "_MAX_INFLIGHT_FLUSHES", 2)
    first_write_started = asyncio.Event()
    release_first_write = asyncio.Event()
    attempts: list[list[str]] = []
    committed: list[dict[str, Any]] = []
    trace: list[dict[str, Any]] = []

    async def delay_first_write(chunk: list[dict[str, Any]]) -> None:
        ids = [event["id"] for event in chunk]
        attempts.append(ids)
        if len(attempts) == 1:
            first_write_started.set()
            await asyncio.wait_for(release_first_write.wait(), timeout=5)
            raise RuntimeError("first write failed")
        if prefix_lost and ids[0] == "ordered-1":
            raise RuntimeError("prefix remains unavailable")
        committed.extend(chunk)

    writes_started_while_blocked = 0
    async for frame in streaming.stream_agent_response(
        _four_token_agent(),
        [],
        {},
        run_id="ordered",
        trace_sink=trace,
        persist_callback=delay_first_write,
    ):
        await asyncio.wait_for(first_write_started.wait(), timeout=2)
        await asyncio.sleep(0)
        if frame.startswith("event: message_end\n"):
            writes_started_while_blocked = len(attempts)
            release_first_write.set()

    assert writes_started_while_blocked == 1
    assert [event["id"] for event in trace] == [f"ordered-{i}" for i in range(1, 7)]
    assert all(event.keys() == {"id", "event", "data"} for event in trace)
    assert attempts[:2] == [["ordered-1"], ["ordered-1", "ordered-2"]]
    if prefix_lost:
        assert committed == [{**trace[2], "_moldy_journal_gap_before": True}, *trace[3:]]
    else:
        assert committed == trace


async def test_committed_legacy_reader_gets_the_opening_event_without_the_commit_interval(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A response that follows the journal shows nothing before the first commit."""
    monkeypatch.setattr(journal_continuity, "_COMMIT_INTERVAL", 60)
    batches: list[list[str]] = []
    received = asyncio.Event()

    async def persist(batch: list[dict[str, Any]]) -> None:
        batches.append([event["id"] for event in batch])
        received.set()

    with committed_journal_scope("r", enabled=True):
        async with aclosing(
            streaming.stream_agent_response(
                _four_token_agent(), [], {}, run_id="r", persist_callback=persist
            )
        ) as stream:
            assert "event: message_start" in await anext(stream)
            await asyncio.wait_for(received.wait(), timeout=0.1)
            assert batches == [["r-1"]]


async def test_an_unjournaled_legacy_stream_keeps_its_opening_event_in_the_first_batch() -> None:
    batches: list[list[str]] = []

    async def persist(batch: list[dict[str, Any]]) -> None:
        batches.append([event["id"] for event in batch])

    async with aclosing(
        streaming.stream_agent_response(
            _four_token_agent(), [], {}, run_id="r", persist_callback=persist
        )
    ) as stream:
        assert "event: message_start" in await anext(stream)
        assert "event: content_delta" in await anext(stream)
        await asyncio.sleep(0.05)
        assert batches == []


async def test_committed_legacy_reader_gets_first_delta_while_model_is_idle() -> None:
    received = asyncio.Event()
    stored: list[str] = []

    async def persist(batch: list[dict[str, Any]]) -> None:
        stored.extend(event["id"] for event in batch)
        if len(stored) > 1:
            received.set()

    with committed_journal_scope("r", enabled=True):
        async with aclosing(
            streaming.stream_agent_response(
                _four_token_agent(), [], {}, run_id="r", persist_callback=persist
            )
        ) as stream:
            assert "event: message_start" in await anext(stream)
            assert "event: content_delta" in await anext(stream)
            await asyncio.wait_for(received.wait(), timeout=1)
            assert stored == ["r-1", "r-2"]
    assert stored == ["r-1", "r-2"]


async def test_remote_legacy_reader_recovers_an_idle_batch_after_write_failure() -> None:
    attempts: list[list[str]] = []
    recovered = asyncio.Event()

    async def persist(batch: list[dict[str, Any]]) -> None:
        attempts.append([event["id"] for event in batch])
        if len(attempts) == 1:
            raise ConnectionError("connection lost")
        recovered.set()

    with committed_journal_scope("r", enabled=True):
        async with aclosing(
            streaming.stream_agent_response(
                _four_token_agent(), [], {}, run_id="r", persist_callback=persist
            )
        ) as stream:
            await anext(stream)
            await anext(stream)
            await asyncio.wait_for(recovered.wait(), timeout=1.5)
    assert attempts == [["r-1"], ["r-1", "r-2"]]
