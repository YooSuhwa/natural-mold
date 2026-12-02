from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncIterator
from contextvars import ContextVar
from typing import Any
from uuid import uuid4

import pytest

from app.agent_runtime.langgraph_streaming import stream_agent_response_langgraph
from app.config import settings
from app.conversation_gate import native_stream
from app.conversation_gate.decisions import GateReason
from app.conversation_gate.policy import GatePolicy
from tests.agent_runtime.langgraph_streaming_fixtures import sse_payload

_HELD = "held-text@example.invalid"


class StalledProducer:
    def __init__(self) -> None:
        self.waiting = asyncio.Event()
        self.closed = asyncio.Event()

    async def astream_events(self, *_: Any, **__: Any) -> AsyncIterator[dict[str, Any]]:
        context: ContextVar[bool] = ContextVar("running")
        token = context.set(True)
        try:
            for seq, data in enumerate(
                [
                    {"event": "message-start", "role": "ai", "id": "answer"},
                    {
                        "event": "content-block-delta",
                        "delta": {"type": "text-delta", "text": _HELD},
                    },
                ],
                start=1,
            ):
                yield {"method": "messages", "params": {"data": data, "namespace": []}, "seq": seq}
            self.waiting.set()
            await asyncio.Event().wait()
        finally:
            # The task that opened the graph must also close it.
            context.reset(token)
            self.closed.set()


@pytest.mark.parametrize("markers", [False, True])
@pytest.mark.parametrize("disconnect", [False, True])
async def test_stalled_producer_closes_on_hold_deadline_or_disconnect(
    monkeypatch: pytest.MonkeyPatch, markers: bool, disconnect: bool
) -> None:
    monkeypatch.setattr(settings, "compaction_marker_enabled", markers)
    monkeypatch.setattr(native_stream, "_PENDING_SECONDS", 60.0 if disconnect else 0.05)
    producer = StalledProducer()
    errors = []
    persisted: list[dict[str, Any]] = []

    async def persist(rows: list[dict[str, Any]]) -> None:
        persisted.extend(rows)

    async def consume() -> list[dict[str, Any]]:
        return [
            sse_payload(chunk)
            async for chunk in stream_agent_response_langgraph(
                producer,
                [],
                {},
                run_id=str(uuid4()),
                output_policy=GatePolicy(uuid4(), "enforce", prohibit_original=True),
                error_sink=errors,
                persist_callback=persist,
            )
        ]

    async with asyncio.timeout(3):
        consumer = asyncio.create_task(consume())
        await producer.waiting.wait()
        if disconnect:
            consumer.cancel()
            with pytest.raises(asyncio.CancelledError):
                await consumer
            assert not errors
        else:
            frames = await consumer
            assert frames[-1]["method"] == "error"
            assert frames[-1]["params"]["data"]["code"] == GateReason.TIMEOUT
            assert errors[0].error.code == GateReason.TIMEOUT
            assert _HELD not in json.dumps(frames)
    assert producer.closed.is_set()
    assert _HELD not in json.dumps(persisted)
