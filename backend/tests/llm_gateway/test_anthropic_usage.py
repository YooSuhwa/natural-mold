"""Claude reports input usage at the start. Later usage counts are cumulative."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from decimal import Decimal
from typing import Any

import httpx2
import pytest
from langchain_core.messages import AIMessage
from langchain_core.messages.ai import add_usage

from app.llm_gateway.contracts import LLMErrorKind, Usage
from app.llm_gateway.guard import usage_of
from app.llm_gateway.ledger import price
from tests import anthropic_wire
from tests.anthropic_wire import AnthropicWire, direct_claude, text
from tests.llm_gateway.fakes import Notes, model, route


@pytest.mark.parametrize("stream", [True, False])
async def test_a_claude_answer_has_the_same_cached_charge_whole_or_streamed(
    stream: bool, monkeypatch: pytest.MonkeyPatch
) -> None:
    wire = AnthropicWire([text("가상 재고")])
    notes = Notes()
    with direct_claude(monkeypatch, wire):
        chat = model("anthropic", notes)
        if stream:
            chunks = [chunk async for chunk in chat.astream("창고")]
            answer = "".join(chunk.text for chunk in chunks)
        else:
            answer = (await chat.ainvoke("창고")).text

    assert answer == "가상 재고"
    [request] = wire.requests
    assert bool(request.get("stream")) is stream
    [outcome] = notes.closed
    usage = outcome.usage
    assert usage and (usage.tokens_in, usage.tokens_out) == (14, 3)
    assert (usage.cache_read, usage.cache_write) == (2, 5)
    rates = route(
        "anthropic",
        input_price=Decimal("0.000010"),
        output_price=Decimal("0.000050"),
        cache_read_price=Decimal("0.000001"),
        cache_write_price=Decimal("0.000012"),
    )
    assert price(rates, usage) == (Decimal("0.000282"), "catalog")


def _change_usage(
    monkeypatch: pytest.MonkeyPatch,
    *totals: dict[str, Any],
) -> None:
    original = anthropic_wire._events

    def events(*args: Any) -> list[dict[str, Any]]:
        items = original(*args)
        end = items[-2]
        assert end["type"] == "message_delta"
        items[-2:-1] = [end | {"usage": current} for current in totals]
        return items

    monkeypatch.setattr(anthropic_wire, "_events", events)


@pytest.mark.parametrize(
    ("totals", "expected"),
    [
        ({"input_tokens": 8, "output_tokens": 4}, Usage(15, 4, 2, 5)),
        ({"cache_creation_input_tokens": 0, "output_tokens": 4}, Usage(9, 4, 2, 0)),
        (
            {"input_tokens": 0, "cache_read_input_tokens": 0, "output_tokens": 3},
            Usage(5, 3, 0, 5),
        ),
        (
            {
                "input_tokens": 7,
                "cache_read_input_tokens": 2,
                "cache_creation_input_tokens": 5,
                "output_tokens": 3,
            },
            Usage(14, 3, 2, 5),
        ),
    ],
)
async def test_only_omitted_input_counts_are_inherited(
    totals: dict[str, int], expected: Usage, monkeypatch: pytest.MonkeyPatch
) -> None:
    _change_usage(monkeypatch, totals)
    notes = Notes()
    with direct_claude(monkeypatch, AnthropicWire([text("응답")])):
        async for _ in model("anthropic", notes).astream("가상 재고"):
            pass
    [outcome] = notes.closed
    assert outcome.usage == expected


async def test_cumulative_totals_are_only_counted_once(monkeypatch: pytest.MonkeyPatch) -> None:
    _change_usage(monkeypatch, {"input_tokens": 8, "output_tokens": 4}, {"output_tokens": 6})
    notes = Notes()
    with direct_claude(monkeypatch, AnthropicWire([text("응답")])):
        observed = None
        async for chunk in model("anthropic", notes).astream("가상 재고"):
            observed = add_usage(observed, chunk.usage_metadata)
    [outcome] = notes.closed
    assert outcome.usage == Usage(15, 6, 2, 5)
    assert observed and observed["input_tokens"] == 15 and observed["output_tokens"] == 6


def _distinct_inputs(monkeypatch: pytest.MonkeyPatch) -> None:
    original = anthropic_wire._events

    def events(*args: Any) -> list[dict[str, Any]]:
        items = original(*args)
        opening = items[0]["message"]
        if opening["id"] == "msg_02":
            opening["usage"] = {"input_tokens": 21, "output_tokens": 0}
        return items

    monkeypatch.setattr(anthropic_wire, "_events", events)


async def test_interleaved_answers_keep_their_own_start_counts(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _distinct_inputs(monkeypatch)
    wire = AnthropicWire([text("가")], [text("나")])
    notes = Notes()
    ready, resume = asyncio.Event(), asyncio.Event()
    with direct_claude(monkeypatch, wire):
        chat = model("anthropic", notes)

        async def first() -> None:
            async for _ in chat.astream("첫 번째"):
                ready.set()
                await resume.wait()

        async with asyncio.TaskGroup() as tasks:
            tasks.create_task(first())
            await ready.wait()
            async for _ in chat.astream("두 번째"):
                pass
            resume.set()

    second, first_result = notes.closed
    assert second.usage == Usage(21, 3)
    assert first_result.usage == Usage(14, 3, 2, 5)


@pytest.mark.parametrize("cancel", [False, True])
async def test_counts_do_not_survive_a_cancelled_or_retried_send(
    cancel: bool, monkeypatch: pytest.MonkeyPatch
) -> None:
    _distinct_inputs(monkeypatch)
    opened = asyncio.Event()

    class InterruptFirst(AnthropicWire):
        def __call__(self, request: httpx2.Request) -> httpx2.Response:
            response = super().__call__(request)
            if len(self.requests) != 1:
                return response

            async def interrupted() -> AsyncIterator[bytes]:
                yield response.content.split(b"\n\n", 1)[0] + b"\n\n"
                opened.set()
                if cancel:
                    await asyncio.Event().wait()
                raise httpx2.RemoteProtocolError("peer closed connection")

            return httpx2.Response(
                200, headers={"content-type": "text/event-stream"}, content=interrupted()
            )

    wire = InterruptFirst([text("가")], [text("나")], [text("다")])
    notes = Notes()
    with direct_claude(monkeypatch, wire):
        chat = model("anthropic", notes)

        async def read() -> str:
            return "".join([piece.text async for piece in chat.astream("가상 재고")])

        if cancel:
            first = asyncio.create_task(read())
            await opened.wait()
            first.cancel()
            with pytest.raises(asyncio.CancelledError):
                await first
        assert await read() == "나"
        assert await read() == "다"

    interrupted, next_answer, fresh = notes.closed
    assert interrupted.failure and interrupted.failure.kind is (
        LLMErrorKind.CANCELLED if cancel else LLMErrorKind.CONNECT
    )
    assert next_answer.usage == Usage(21, 3)
    assert fresh.usage == Usage(14, 3, 2, 5)


FIVE = {"cache_creation_input_tokens": 5}
LATER = {"ephemeral_5m_input_tokens": 2, "ephemeral_1h_input_tokens": 3}


@pytest.mark.parametrize(
    ("five", "hour", "totals", "expected"),
    [
        (2, 3, [{}], (5, 3)),
        (0, 5, [{"cache_creation_input_tokens": 5}], (5, 5)),
        (2, 3, [{"cache_creation_input_tokens": 5}], (5, 3)),
        (2, 3, [{"cache_creation_input_tokens": 5}, {}], (5, 3)),
        (0, 5, [{"cache_creation_input_tokens": 9}], (9, 9)),
        (5, 0, [{"cache_creation_input_tokens": 9}], (9, 0)),
        (2, 3, [{"cache_creation_input_tokens": 9}], (9, 3)),
        (2, 3, [{"cache_creation_input_tokens": 1}], (1, 1)),
        (0, 5, [{"cache_creation_input_tokens": 0}], (0, 0)),
        (0, 0, [{"cache_creation_input_tokens": 4}], (4, 0)),
        (0, 5, [{"cache_creation": LATER, **FIVE}, FIVE], (5, 3)),
        (0, 5, [{"cache_creation": LATER, **FIVE}, {}], (5, 3)),
    ],
)
async def test_cache_creation_broken_down_by_ttl_is_counted_once(
    monkeypatch: pytest.MonkeyPatch,
    five: int,
    hour: int,
    totals: list[dict[str, Any]],
    expected: tuple[int, int],
) -> None:
    _change_usage(monkeypatch, *(total | {"output_tokens": 3} for total in totals))
    original = anthropic_wire._events

    def events(*args: Any) -> list[dict[str, Any]]:
        items = original(*args)
        items[0]["message"]["usage"] |= {
            "cache_creation_input_tokens": five + hour,
            "cache_creation": {
                "ephemeral_5m_input_tokens": five,
                "ephemeral_1h_input_tokens": hour,
            },
        }
        return items

    monkeypatch.setattr(anthropic_wire, "_events", events)
    notes = Notes()
    with direct_claude(monkeypatch, AnthropicWire([text("응답")])):
        observed = None
        async for chunk in model("anthropic", notes).astream("가상 재고"):
            observed = add_usage(observed, chunk.usage_metadata)
    [outcome] = notes.closed
    written, kept_an_hour = expected
    assert outcome.usage == Usage(9 + written, 3, 2, written, cache_write_hour=kept_an_hour)
    assert usage_of(AIMessage("", usage_metadata=observed)) == outcome.usage
