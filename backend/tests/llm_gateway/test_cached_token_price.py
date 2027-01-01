"""Cached input is priced alike in the answer, the run and the daily total."""

from __future__ import annotations

import json
from contextlib import AbstractContextManager, nullcontext
from decimal import Decimal
from typing import Any
from uuid import uuid4

import httpx2
import pytest
from langchain_core.messages import AIMessage
from langchain_core.outputs import ChatGeneration, LLMResult
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.agent_runtime.ag_ui_v1_usage import RunUsage, message_usage_sample
from app.agent_runtime.message_utils import extract_usage_breakdown
from app.agent_runtime.protocol_usage_normalization import (
    InputRate,
    estimated_usage_cost,
    usage_candidate_from_mapping,
)
from app.agent_runtime.run_metrics import RunMetricsAccumulator
from app.agent_runtime.runtime_config import AgentConfig
from app.agent_runtime.spend_callback import SpendCallback
from app.conversation_gate.message_usage import checked_usage_fields
from app.conversation_gate.policy import GatePolicy
from app.llm_gateway import receipts
from app.llm_gateway.capabilities import catalog_details
from app.llm_gateway.contracts import CallSpec, Usage
from app.llm_gateway.credentials import model_route
from app.llm_gateway.guard import usage_of
from app.llm_gateway.ledger import PostgresLedger, price
from app.models.agent import Agent
from app.models.conversation import Conversation
from app.models.model import Model
from app.models.spend_event import SpendEvent
from app.services.chat.usage import _resolve_agent_model_pricing
from tests import anthropic_wire
from tests.anthropic_wire import AnthropicWire, direct_claude, text
from tests.authz.lease_provider_wire import model_for, one_wire_for_both_paths
from tests.authz.unit_scope_fixture import unit_context
from tests.conftest import TestSession, make_model
from tests.llm_gateway.fakes import ANSWERS, Provider, frame, model, route
from tests.llm_gateway.test_gateway_answers import GATEWAY, _stream, every_answer, every_path
from tests.llm_gateway.test_send_authorization import running as running

PRICES: dict[str, Decimal | None] = {
    "cost_per_input_token": Decimal("0.000002"),
    "cost_per_output_token": Decimal("0.00001"),
    "cost_per_cache_read_token": Decimal("0.0000001"),
    "cost_per_cache_write_token": Decimal("0.0000025"),
}
NO_CACHE_PRICES = {**PRICES, "cost_per_cache_read_token": None, "cost_per_cache_write_token": None}
NONE: dict[str, int] = {}
FIVE_MINUTES = {"cache_read": 9_000, "cache_creation": 0, "ephemeral_5m_input_tokens": 500}
ONE_HOUR = {"cache_read": 9_000, "cache_creation": 0, "ephemeral_1h_input_tokens": 500}
OPENAI = {"cache_read": 9_000}
OPENAI_WRITE = {"cache_read": 9_000, "cache_creation": 500}
table = pytest.mark.parametrize(
    ("details", "expected"),
    [
        (FIVE_MINUTES, 0.00315),
        (ONE_HOUR, 0.0039),
        (OPENAI, 0.0029),
        (OPENAI_WRITE, 0.00315),
        (NONE, 0.02),
    ],
    ids=["five minutes", "one hour", "openai", "openai write", "not cached"],
)


def _model(prices: dict[str, Decimal | None] = PRICES) -> Model:
    return Model(provider="anthropic", model_name="m", display_name="m", **prices)


def _answer(details: dict[str, int], **usage: Any) -> AIMessage:
    """Ten thousand input tokens, and no output so that the input price stands alone."""
    counts = {"input_tokens": 10_000, "output_tokens": 0, "total_tokens": 10_000}
    return AIMessage(
        "답", id="answer", usage_metadata={**counts, "input_token_details": details, **usage}
    )


def _config(source: Model) -> AgentConfig:
    return AgentConfig(
        "anthropic",
        "m",
        None,
        None,
        "",
        [],
        "thread",
        org_context=unit_context(uuid4()),
        cost_per_input_token=float(source.cost_per_input_token or 0),
        cost_per_output_token=float(source.cost_per_output_token or 0),
        model_catalog=catalog_details(source),
    )


async def _prices(message: AIMessage, source: Model) -> dict[str, float | None]:
    """What each place shows for one answer."""
    cfg = _config(source)
    rates = dict(
        zip(("cost_per_input_token", "cost_per_output_token"), cfg.stream_token_rates, strict=True)
    )
    shown = extract_usage_breakdown(message, **rates)
    live = usage_candidate_from_mapping(message.model_dump(), **rates)
    policy = GatePolicy(tenant_id=uuid4(), mode="enforce")
    checked = await checked_usage_fields(policy, message.model_dump())
    protected = usage_candidate_from_mapping(checked, **rates, bounded_usage=True)
    metrics = RunMetricsAccumulator(started_at=None)
    callback, run = SpendCallback(cfg, {}, metrics), uuid4()
    await callback.on_chat_model_start({}, [[]], run_id=run)
    await callback.on_llm_end(
        LLMResult(generations=[[ChatGeneration(message=message)]]), run_id=run
    )
    [charge] = callback.sink["_model_charges"].values()
    usage = usage_of(message)
    assert shown and live and protected and usage
    booked, _ = price(
        route(
            "anthropic",
            input_price=source.cost_per_input_token,
            output_price=source.cost_per_output_token,
            cache_read_price=source.cost_per_cache_read_token,
            cache_write_price=source.cost_per_cache_write_token,
        ),
        usage,
    )
    return {
        "answer": shown.estimated_cost,
        "live answer": live["estimated_cost"],
        "protected chat": protected["estimated_cost"],
        "run": metrics.finalize("completed").estimated_cost,
        "charge": charge.cost_usd,
        "daily total": float(booked),
    }


def _everywhere(prices: dict[str, float | None], expected: float) -> None:
    assert prices == dict.fromkeys(prices, pytest.approx(expected, abs=1e-9))


@table
async def test_every_place_shows_what_the_provider_charges(
    details: dict[str, int], expected: float
) -> None:
    _everywhere(await _prices(_answer(details), _model()), expected)


@table
async def test_a_model_without_cache_prices_uses_the_input_price_everywhere(
    details: dict[str, int], expected: float
) -> None:
    del expected
    _everywhere(await _prices(_answer(details), _model(NO_CACHE_PRICES)), 0.02)


async def test_writes_of_both_lengths_are_counted_once() -> None:
    parts = {"ephemeral_5m_input_tokens": 200, "ephemeral_1h_input_tokens": 300}
    expected = 0.0009 + 200 * 0.0000025 + 300 * 0.000004 + 500 * 0.000002
    for total in (0, 500):
        message = _answer({"cache_read": 9_000, "cache_creation": total, **parts})
        _everywhere(await _prices(message, _model()), expected)


def test_one_hour_writes_never_exceed_all_writes() -> None:
    details = {"cache_creation": 0, "ephemeral_1h_input_tokens": 500}
    usage = {"prompt_tokens": 10_000, "completion_tokens": 0, "input_token_details": details}
    priced = estimated_usage_cost(
        usage,
        prompt_tokens=10_000,
        completion_tokens=0,
        cache_creation_tokens=200,
        cost_per_input_token=InputRate.of(0.000002, cache_write=0.0000025),
        cost_per_output_token=0.00001,
    )
    booked, _ = price(
        route(
            "anthropic",
            input_price=Decimal("0.000002"),
            output_price=Decimal("0.00001"),
            cache_write_price=Decimal("0.0000025"),
        ),
        Usage(10_000, 0, cache_write=200, cache_write_hour=500),
    )
    assert priced == float(booked) == 0.0204


@pytest.mark.parametrize("prices", [PRICES, NO_CACHE_PRICES])
async def test_the_price_that_a_gateway_reports_comes_first(
    prices: dict[str, Decimal | None],
) -> None:
    message = _answer(FIVE_MINUTES, moldy_cost_usd_e8=123_000)
    _everywhere(await _prices(message, _model(prices)), 0.00123)


async def test_a_run_shows_the_price_that_a_gateway_reports_at_the_end_of_a_stream() -> None:
    message = _answer(FIVE_MINUTES)
    message.response_metadata = {"moldy_cost_usd_e8": 123_000}
    prices = await _prices(message, _model())
    del prices["daily total"]
    _everywhere(prices, 0.00123)


async def test_a_streamed_call_outside_the_ledger_is_charged_what_the_gateway_reports(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    usage = {"prompt_tokens": 10, "completion_tokens": 4, "total_tokens": 14, "cost": 0.0123}
    billed = frame() | {"choices": [], "usage": usage}
    callback = SpendCallback(_config(_model()), {}, RunMetricsAccumulator(started_at=None))
    with one_wire_for_both_paths(monkeypatch, lambda _: _stream(frame("답"), billed)):
        async with model_for(False, "openai_compatible", GATEWAY) as chat:
            stream = await chat.astream_events("질문", {"callbacks": [callback]}, version="v3")
            assert await stream.text == "답"
    [charge] = callback.sink["_model_charges"].values()
    assert charge.cost_usd == 0.0123


@pytest.mark.parametrize(
    "reported",
    [
        {"prompt_tokens_details": {"cached_tokens": 9_000}, "cache_creation_input_tokens": 500},
        {"prompt_tokens_details": {"cached_tokens": 9_000, "cache_write_tokens": 500}},
        {
            "prompt_tokens_details": {"cached_tokens": 9_000, "cache_write_tokens": 500},
            "cache_creation_input_tokens": 500,
        },
    ],
    ids=["litellm", "openrouter", "both"],
)
@pytest.mark.parametrize("provider", ["openai_compatible", "openrouter", "custom"])
@every_path
@every_answer
async def test_what_a_gateway_wrote_to_the_cache_is_charged_once(
    monkeypatch: pytest.MonkeyPatch,
    leased: bool | str,
    stream: bool,
    provider: str,
    reported: dict[str, Any],
) -> None:
    counts = {"prompt_tokens": 10_000, "completion_tokens": 0, "total_tokens": 10_000}
    usage = {**counts, "cache_read_input_tokens": 9_000, **reported}

    def respond(request: httpx2.Request) -> httpx2.Response:
        if json.loads(request.content).get("stream"):
            return _stream(frame("답"), frame() | {"choices": [], "usage": usage})
        return httpx2.Response(200, json=ANSWERS["openai"]("답") | {"usage": usage})

    answer: Any = None
    with one_wire_for_both_paths(monkeypatch, respond):
        async with model_for(leased, provider, GATEWAY, "claude-sonnet-5-5") as chat:
            if stream:
                async for piece in chat.astream("질문"):
                    answer = piece if answer is None else answer + piece
            else:
                answer = await chat.ainvoke("질문")

    found = usage_of(answer)
    assert found and (found.tokens_in, found.cache_read, found.cache_write) == (10_000, 9_000, 500)
    _everywhere(await _prices(answer, _model()), 0.00315)


@pytest.mark.parametrize("details", [FIVE_MINUTES, ONE_HOUR], ids=["five minutes", "one hour"])
async def test_the_cache_writes_of_an_answer_are_shown(details: dict[str, int]) -> None:
    message = _answer(details)
    data = message.model_dump()
    shown, live = extract_usage_breakdown(message), usage_candidate_from_mapping(data)
    assert shown and shown.cache_creation_tokens == 500
    assert live and live["cache_creation_tokens"] == 500
    sample = message_usage_sample(data, {})
    assert sample and sample[0].cache_write_input_tokens == 500


@pytest.mark.parametrize("details", [FIVE_MINUTES, ONE_HOUR], ids=["five minutes", "one hour"])
def test_the_usage_of_a_cached_answer_still_belongs_to_its_message(
    details: dict[str, int],
) -> None:
    data = _answer(details).model_dump()
    live = usage_candidate_from_mapping(data)
    assert live
    usage = RunUsage()
    usage.observe_message(data, subagent_run_id=None, public_message_id="shown", event_id="e1")
    owner = usage.observe_usage(
        {**live, "assistant_msg_id": "answer"},
        subagent_run_id=None,
        public_message_id="shown",
        event_id="e1:usage",
    )
    assert owner == "shown"


@table
async def test_an_old_answer_is_shown_at_the_same_price(
    db: AsyncSession, running: CallSpec, details: dict[str, int], expected: float
) -> None:
    agent = await db.get_one(Agent, running.agent_id)
    source = await db.get_one(Model, agent.model_id)
    for name, value in PRICES.items():
        setattr(source, name, value)
    await db.commit()
    chat = (await db.scalars(select(Conversation).where(Conversation.agent_id == agent.id))).one()
    rate_in, rate_out = await _resolve_agent_model_pricing(db, chat)
    shown = extract_usage_breakdown(
        _answer(details), cost_per_input_token=rate_in, cost_per_output_token=rate_out
    )
    assert shown and shown.estimated_cost == pytest.approx(expected, abs=1e-9)


def _wire(
    monkeypatch: pytest.MonkeyPatch, details: dict[str, int]
) -> AbstractContextManager[Provider | None]:
    """A provider that streams an answer with these counts in its own form."""
    if details in (OPENAI, OPENAI_WRITE):
        usage = {
            "prompt_tokens": 10_000,
            "completion_tokens": 3,
            "total_tokens": 10_003,
            "prompt_tokens_details": {
                "cached_tokens": details["cache_read"],
                "cache_write_tokens": details.get("cache_creation"),
            },
        }
        billed = frame() | {"choices": [], "usage": usage}
        return nullcontext(Provider([frame("답"), billed, "[DONE]"]).install(monkeypatch))
    lengths = {
        name: details.get(name, 0)
        for name in ("ephemeral_5m_input_tokens", "ephemeral_1h_input_tokens")
    }
    read, written = details.get("cache_read", 0), sum(lengths.values())
    original = anthropic_wire._events

    def events(*args: Any) -> list[dict[str, Any]]:
        items = original(*args)
        items[0]["message"]["usage"] = {
            "input_tokens": 10_000 - read - written,
            "output_tokens": 0,
            "cache_read_input_tokens": read,
            "cache_creation_input_tokens": written,
            "cache_creation": lengths,
        }
        return items

    monkeypatch.setattr(anthropic_wire, "_events", events)
    return direct_claude(monkeypatch, AnthropicWire([text("답")]))


@table
async def test_a_streamed_answer_is_booked_at_the_price_that_it_shows(
    db: AsyncSession,
    running: CallSpec,
    monkeypatch: pytest.MonkeyPatch,
    details: dict[str, int],
    expected: float,
) -> None:
    provider = "openai" if details in (OPENAI, OPENAI_WRITE) else "anthropic"
    source = await make_model(db, provider=provider, model_name="priced")
    for name, value in PRICES.items():
        setattr(source, name, value)
    source.cost_per_output_token = Decimal(0)
    await db.commit()
    target = model_route(source, "test")
    run, answer = uuid4(), None
    receipt = receipts.start(run)
    with _wire(monkeypatch, details):
        chat = model(provider, PostgresLedger(TestSession), spec=running, route_=target)
        async for piece in chat.astream("오늘 할 일은?", config={"run_id": run}):
            answer = piece if answer is None else answer + piece
    receipt.active = False
    assert isinstance(answer, AIMessage) and receipt.charge
    rate_in, rate_out = _config(source).stream_token_rates
    shown = extract_usage_breakdown(
        answer, cost_per_input_token=rate_in, cost_per_output_token=rate_out
    )
    [event] = (await db.scalars(select(SpendEvent))).all()
    assert shown and shown.cache_creation_tokens == (
        500 if details in (FIVE_MINUTES, ONE_HOUR, OPENAI_WRITE) else 0
    )
    _everywhere(
        {
            "answer": shown.estimated_cost,
            "run": receipt.charge.cost_usd,
            "daily total": float(event.cost_usd or 0),
        },
        expected,
    )


def test_an_input_rate_is_saved_and_compared_as_a_plain_number() -> None:
    rate = InputRate.of(Decimal("0.000002"), cache_read=Decimal("0.0000001"), cache_write=None)
    assert rate == 0.000002 and json.dumps([rate]) == json.dumps([0.000002])
    assert InputRate.of(None, cache_read=1, cache_write=1) is None
