"""Check the saved charges and the available budget after a synthetic model response."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any
from uuid import uuid4

import httpx
import openai
import pytest
from langchain.agents import create_agent
from langchain_core.messages import AIMessage, AIMessageChunk, HumanMessage
from langchain_core.messages.ai import UsageMetadata
from langchain_core.outputs import ChatGeneration, ChatGenerationChunk, ChatResult
from langgraph.checkpoint.memory import InMemorySaver
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.agent_runtime.stream_retry_policy import PartialModelStreamError
from app.llm_authz.contract import REASON, VERDICT, Refusal
from app.llm_gateway.contracts import (
    BudgetExceeded,
    CallSpec,
    Failure,
    LLMErrorKind,
    LogicalCall,
    ModelInput,
    Outcome,
    Route,
    RouteCall,
    Ticket,
    Usage,
)
from app.llm_gateway.guard import GatewayGuard
from app.llm_gateway.ledger import LONGEST_CALL, Mode, PostgresLedger
from app.llm_gateway.middleware import RouteFallbackMiddleware
from app.models.agent import Agent
from app.models.execution_contract import (
    Attempt,
    BudgetPeriod,
    ChargeLink,
    CompanyCharge,
    Reservation,
)
from app.models.model import Model
from app.models.organization import Tenant
from app.models.spend_event import SpendEvent
from app.services.execution_contract.identity import ContractError
from tests.authz.g03_support import seed_conversation
from tests.authz.unit_scope_fixture import TEST_ORG_ID, TEST_TENANT_ID
from tests.conftest import TEST_USER_ID, TestSession
from tests.llm_gateway.fakes import Cut, Provider, frame, model, no_wait, route
from tests.llm_gateway.test_attempts import LONG, QUOTA, WRONG

INPUT = Decimal("0.000001")
OUTPUT = Decimal("0.000004")
ANSWER = Decimal("0.000026")


@pytest.fixture
async def priced_call(db: AsyncSession) -> tuple[CallSpec, Route]:
    chat = await seed_conversation(db)
    company = await db.get_one(Tenant, TEST_TENANT_ID)
    company.limits = {"monthly_spend_limit": "5.00"}
    agent = await db.get_one(Agent, chat.agent_id)
    registered = await db.get_one(Model, agent.model_id)
    primary = route(
        model_id=registered.id, input_price=INPUT, output_price=OUTPUT, max_output_tokens=1000
    )
    registered.model_name = primary.model_name
    registered.cost_per_input_token = INPUT
    registered.cost_per_output_token = OUTPUT
    await db.commit()
    return CallSpec("chat", TEST_TENANT_ID, TEST_ORG_ID, TEST_USER_ID, agent.id, uuid4()), primary


async def _budget(db: AsyncSession, expected: Decimal) -> None:
    periods = (await db.scalars(select(BudgetPeriod).where(BudgetPeriod.axis == "tenant"))).all()
    assert periods and all(p.held == 0 and p.posted == expected for p in periods)
    charges = await db.scalars(select(SpendEvent.cost_usd))
    assert sum((value or Decimal(0) for value in charges), Decimal(0)) == expected


@pytest.mark.parametrize(
    ("response", "kind", "refusal"),
    [
        (QUOTA, "quota", None),
        (401, "auth", None),
        (403, "auth", None),
        (404, "model_gone", None),
        (WRONG, "bad_request", None),
        (LONG, "context", None),
        (403, "auth", Refusal.CREDENTIAL),
    ],
)
async def test_only_the_model_that_answered_is_charged_after_a_refusal(
    db: AsyncSession,
    priced_call: tuple[CallSpec, Route],
    monkeypatch: pytest.MonkeyPatch,
    response: Any,
    kind: str,
    refusal: Refusal | None,
) -> None:
    spec, first = priced_call
    other = route("anthropic", input_price=INPUT, output_price=OUTPUT)
    db.add(
        Model(
            id=other.model_id,
            provider=other.provider,
            model_name=other.model_name,
            display_name="가상 예비 모델",
            cost_per_input_token=INPUT,
            cost_per_output_token=OUTPUT,
        )
    )
    await db.commit()
    headers = {VERDICT: "denied", REASON: refusal.value} if refusal else {}
    Provider(response, "예비 모델의 응답", headers=headers).install(monkeypatch)
    ledger = PostgresLedger(TestSession)
    primary = model("openai", ledger, spec=spec, route_=first, params={"context_window": 8000})
    backup = model("anthropic", ledger, spec=spec, route_=other, params={"context_window": 200000})
    middleware: list[Any] = [RouteFallbackMiddleware([backup])]
    agent = create_agent(primary, middleware=middleware, checkpointer=InMemorySaver())
    result = await agent.ainvoke(
        {"messages": [HumanMessage("창고 재고")]},
        config={"configurable": {"thread_id": "inventory"}},
        durability="sync",
    )
    assert result["messages"][-1].text == "예비 모델의 응답"
    failed = (await db.scalars(select(Attempt).where(Attempt.model_id == first.model_id))).one()
    assert (failed.outcome, failed.error_kind, failed.lost_amount) == ("failed", kind, None)
    released = await db.scalar(select(Reservation).where(Reservation.effect_id == failed.effect_id))
    assert released and released.state == "released" and not released.actual_amount
    event = (await db.scalars(select(SpendEvent))).one()
    assert (event.model_id, event.cost_usd, event.cost_source) == (
        other.model_id,
        ANSWER,
        "catalog",
    )
    await _budget(db, ANSWER)


@pytest.mark.parametrize(
    ("response", "headers", "kind", "lost"),
    [
        (httpx.ConnectError, {}, "connect", False),
        (503, {}, "server", False),
        (429, {}, "rate_limit", False),
        (503, {VERDICT: "unavailable"}, "gateway", False),
        (httpx.ReadError, {}, "connect", True),
        (httpx.ReadTimeout, {}, "timeout", True),
        (504, {}, "timeout", True),
    ],
)
async def test_a_recovered_send_bills_only_input_for_an_uncertain_delivery(
    db: AsyncSession,
    priced_call: tuple[CallSpec, Route],
    monkeypatch: pytest.MonkeyPatch,
    response: Any,
    headers: dict[str, str],
    kind: str,
    lost: bool,
) -> None:
    spec, primary = priced_call
    Provider(response, "받았습니다", headers=headers).install(monkeypatch)
    chat = model("openai", PostgresLedger(TestSession), spec=spec, route_=primary)
    assert (await chat.ainvoke("재고")).text == "받았습니다"
    failed = (await db.scalars(select(Attempt).where(Attempt.outcome == "failed"))).one()
    assert failed.error_kind == kind
    estimate = await db.get(SpendEvent, (spec.tenant_id, failed.attempt_id))
    if lost:
        assert estimate and estimate.cost_source == failed.cost_source == "estimate"
        assert estimate.tokens_in and estimate.tokens_out == 0
        assert estimate.cost_usd == estimate.tokens_in * INPUT == failed.lost_amount
    else:
        assert estimate is None and failed.lost_amount is None
    await _budget(db, ANSWER + (failed.lost_amount or Decimal(0)))


@pytest.mark.parametrize("reason", [Refusal.RUN_ENDED, Refusal.COMPANY, Refusal.MODEL])
async def test_a_policy_denial_releases_the_hold_without_a_receipt(
    db: AsyncSession,
    priced_call: tuple[CallSpec, Route],
    monkeypatch: pytest.MonkeyPatch,
    reason: Refusal,
) -> None:
    spec, primary = priced_call
    Provider(403, headers={VERDICT: "denied", REASON: reason.value}).install(monkeypatch)
    with pytest.raises(openai.PermissionDeniedError):
        await model("openai", PostgresLedger(TestSession), spec=spec, route_=primary).ainvoke(
            "재고"
        )
    attempt = (await db.scalars(select(Attempt))).one()
    assert (attempt.error_kind, attempt.lost_amount) == ("denied", None)
    assert (await db.scalars(select(Reservation))).one().state == "released"
    assert await db.scalar(select(SpendEvent)) is None
    await _budget(db, Decimal(0))


@pytest.mark.parametrize("cancel", [False, True])
async def test_only_received_text_is_billed_when_the_answer_stops(
    db: AsyncSession,
    priced_call: tuple[CallSpec, Route],
    monkeypatch: pytest.MonkeyPatch,
    cancel: bool,
) -> None:
    spec, primary = priced_call
    settled = asyncio.Event()

    class ObservedLedger(PostgresLedger):
        async def close(self, call: RouteCall, ticket: Ticket, outcome: Outcome) -> Decimal | None:
            amount = await super().close(call, ticket, outcome)
            if outcome.final:
                settled.set()
            return amount

    Provider([frame("여섯글자응답"), Cut]).install(monkeypatch)
    chat = model("openai", ObservedLedger(TestSession), spec=spec, route_=primary)
    stream = chat.astream("재고")
    assert (await anext(stream)).text == "여섯글자응답"
    if cancel:
        await stream.aclose()
    else:
        with pytest.raises(PartialModelStreamError):
            await anext(stream)
    async with asyncio.timeout(30):
        await settled.wait()
    attempt = (await db.scalars(select(Attempt))).one()
    assert attempt.error_kind == ("cancelled" if cancel else "partial")
    event = (await db.scalars(select(SpendEvent))).one()
    assert event.tokens_in and event.tokens_out == 3
    assert event.cost_source == "estimate"
    assert event.cost_usd is not None
    assert event.cost_usd == INPUT * event.tokens_in + OUTPUT * 3
    await _budget(db, event.cost_usd)


@pytest.mark.parametrize(
    ("rate", "reported", "expected", "source"),
    [
        (INPUT, None, ANSWER, "catalog"),
        (INPUT, Decimal("0.000005681"), Decimal("0.00000569"), "provider"),
        (INPUT, Decimal(0), Decimal(0), "provider"),
        (None, None, Decimal(0), "unknown"),
    ],
)
async def test_closing_an_attempt_twice_preserves_the_first_receipt(
    db: AsyncSession,
    priced_call: tuple[CallSpec, Route],
    rate: Decimal | None,
    reported: Decimal | None,
    expected: Decimal,
    source: str,
) -> None:
    spec, primary = priced_call
    call = RouteCall(LogicalCall(), spec, replace(primary, input_price=rate), 10, 4, sends=1)
    ledger = PostgresLedger(TestSession)
    ticket = await ledger.open(call)
    answer = Outcome("success", Usage(10, 4, provider_cost=reported))
    assert await ledger.close(call, ticket, answer) == expected
    assert await ledger.close(call, ticket, Outcome("success", Usage(500, 500))) is None
    event = (await db.scalars(select(SpendEvent))).one()
    assert (event.cost_usd, event.cost_source, event.tokens_in) == (expected, source, 10)
    await _budget(db, expected)


@pytest.mark.parametrize("mode", ["off", "observe", "enforce"])
async def test_budget_policy_at_the_limit_and_after_an_overrun(
    db: AsyncSession,
    priced_call: tuple[CallSpec, Route],
    mode: Mode,
) -> None:
    spec, primary = priced_call
    tenant = await db.get_one(Tenant, TEST_TENANT_ID)
    tenant.limits = {"monthly_spend_limit": "0.000026"}
    await db.commit()
    ledger = PostgresLedger(TestSession, limits=mode)
    first = RouteCall(LogicalCall(), spec, primary, 10, 4, sends=1)
    ticket = await ledger.open(first)
    actual = Decimal("0.000030")
    assert await ledger.close(first, ticket, Outcome("success", Usage(10, 5))) == actual
    second = RouteCall(LogicalCall(), spec, primary, 10, 4, sends=1)
    if mode == "enforce":
        with pytest.raises(BudgetExceeded):
            await ledger.open(second)
        await _budget(db, actual)
    else:
        next_ticket = await ledger.open(second)
        assert await ledger.close(second, next_ticket, Outcome("success", Usage(10, 4))) == ANSWER
        if mode == "observe":
            await _budget(db, actual + ANSWER)
        else:
            assert await db.scalar(select(BudgetPeriod)) is None
            costs = await db.scalars(select(SpendEvent.cost_usd))
            assert sum(cost or Decimal(0) for cost in costs) == actual + ANSWER


@pytest.mark.parametrize(
    ("model_limit", "explicit", "reserved"),
    [(128000, None, 8192), (1000, None, 1000), (None, None, 8192), (128000, 10000, 10000)],
)
async def test_reserving_for_output_does_not_change_the_requested_limit(
    db: AsyncSession,
    priced_call: tuple[CallSpec, Route],
    monkeypatch: pytest.MonkeyPatch,
    model_limit: int | None,
    explicit: int | None,
    reserved: int,
) -> None:
    spec, selected = priced_call
    primary = replace(selected, max_output_tokens=model_limit, input_price=Decimal(0))
    wire = Provider("응답").install(monkeypatch)
    chat = model("openai", PostgresLedger(TestSession), spec=spec, route_=primary)
    options = {} if explicit is None else {"max_tokens": explicit}
    await chat.ainvoke("재고", **options)
    request = wire.sent[0][1]
    assert request.get("max_completion_tokens", request.get("max_tokens")) == explicit
    hold = (await db.scalars(select(Reservation))).one()
    assert hold.quote_kind == "estimate" and hold.actual_amount == 4 * OUTPUT
    assert hold.max_amount == reserved * OUTPUT
    await _budget(db, 4 * OUTPUT)


@pytest.mark.parametrize(
    ("status", "limit", "mode", "allowed", "total"),
    [
        (504, "0.05", "enforce", False, "0.03"),
        (504, "0.07999999", "enforce", False, "0.03"),
        (504, "0.08", "enforce", True, "0.08"),
        (503, "0.05", "enforce", True, "0.05"),
        (504, "0.05", "observe", True, "0.08"),
        (504, "0.05", "off", True, "0.08"),
    ],
)
async def test_an_uncertain_send_counts_against_the_next_send(
    db: AsyncSession,
    priced_call: tuple[CallSpec, Route],
    status: int,
    limit: str,
    mode: Mode,
    allowed: bool,
    total: str,
) -> None:
    spec, selected = priced_call
    tenant = await db.get_one(Tenant, spec.tenant_id)
    tenant.limits = {"monthly_spend_limit": limit}
    await db.commit()
    primary = replace(selected, input_price=Decimal("0.01"), output_price=Decimal("0.01"))
    guard = GatewayGuard.of(
        replace(spec, max_output_tokens=2),
        primary,
        PostgresLedger(TestSession, limits=mode),
        sleep=no_wait,
    )
    responses = iter([status, 200])
    answered = False

    async def send() -> Usage:
        nonlocal answered
        response = httpx.Response(
            next(responses), request=httpx.Request("POST", "https://example.test")
        )
        response.raise_for_status()
        answered = True
        return Usage(3, 2)

    if allowed:
        assert await guard.send(send, input_tokens=3, measure=lambda reply: reply) == Usage(3, 2)
    else:
        with pytest.raises(BudgetExceeded, match="tenant"):
            await guard.send(send, input_tokens=3, measure=lambda reply: reply)
    assert answered == allowed
    hold = (await db.scalars(select(Reservation))).one()
    assert hold.state == "settled" and hold.actual_amount == Decimal(total)
    if mode == "off":
        assert await db.scalar(select(BudgetPeriod)) is None
    else:
        await _budget(db, Decimal(total))


@pytest.mark.parametrize("streamed", [False, True], ids=["reply", "stream"])
@pytest.mark.parametrize("reported", [False, True], ids=["missing", "reported"])
async def test_a_completed_chat_prices_the_answer_once(
    db: AsyncSession,
    priced_call: tuple[CallSpec, Route],
    streamed: bool,
    reported: bool,
) -> None:
    guard = GatewayGuard.of(*priced_call, PostgresLedger(TestSession))
    call = ModelInput([HumanMessage("자료를 요약해 주세요.")], {})
    counts = UsageMetadata(input_tokens=11, output_tokens=7, total_tokens=18) if reported else None
    if streamed:

        async def pieces() -> AsyncIterator[ChatGenerationChunk]:
            for part in ("첫", "째", "줄🌐!"):
                yield ChatGenerationChunk(message=AIMessageChunk(content=part))
            if counts:
                yield ChatGenerationChunk(message=AIMessageChunk(content="", usage_metadata=counts))

        chunks = [chunk async for chunk in guard.stream(pieces, call=call)]
        assert "".join(chunk.text for chunk in chunks) == "첫째줄🌐!"
    else:

        async def reply() -> ChatResult:
            message = AIMessage("첫째줄🌐!", usage_metadata=counts)
            return ChatResult(generations=[ChatGeneration(message=message)])

        result = await guard.send(reply, call=call)
        assert result.generations[0].text == "첫째줄🌐!"

    event = (await db.scalars(select(SpendEvent))).one()
    attempt = (await db.scalars(select(Attempt))).one()
    assert event.tokens_in
    if reported:
        assert event.tokens_in == 11
    expected = 7 if reported else 3
    assert event.tokens_out == attempt.tokens_out == expected
    assert event.cost_source == attempt.cost_source == ("catalog" if reported else "estimate")
    amount = event.tokens_in * INPUT + expected * OUTPUT
    assert event.cost_usd == amount
    await _budget(db, amount)


@pytest.mark.parametrize(("price", "source"), [(INPUT, "estimate"), (None, "unknown")])
async def test_an_answer_without_usage_records_the_input_estimate(
    db: AsyncSession,
    priced_call: tuple[CallSpec, Route],
    price: Decimal | None,
    source: str,
) -> None:
    spec, primary = priced_call
    call = RouteCall(LogicalCall(), spec, replace(primary, input_price=price), 10, 4, sends=1)
    ledger = PostgresLedger(TestSession)
    ticket = await ledger.open(call)
    amount = 10 * (price or Decimal(0))
    assert await ledger.close(call, ticket, Outcome("success")) == amount
    attempt = await db.get_one(Attempt, ticket.attempt_id)
    event = (await db.scalars(select(SpendEvent))).one()
    assert attempt.cost_source == event.cost_source == source
    assert (event.tokens_in, event.tokens_out, event.cost_usd) == (10, 0, amount)
    await _budget(db, amount)


@pytest.mark.parametrize(("rate", "source"), [(Decimal(0), "estimate"), (None, "unknown")])
async def test_a_zero_input_receipt_survives_an_unsent_retry(
    db: AsyncSession,
    priced_call: tuple[CallSpec, Route],
    rate: Decimal | None,
    source: str,
) -> None:
    spec, primary = priced_call
    ledger = PostgresLedger(TestSession)
    call = RouteCall(LogicalCall(), spec, replace(primary, input_price=rate), 10, 4, sends=1)
    first = await ledger.open(call)
    timeout = Failure(LLMErrorKind.TIMEOUT, "maybe", 504)
    await ledger.close(call, first, Outcome("failed", failure=timeout, final=False))
    async with TestSession() as review:
        entry = await review.get_one(SpendEvent, (spec.tenant_id, first.attempt_id))
        assert (entry.tokens_in, entry.cost_usd, entry.cost_source) == (10, 0, source)

    call.sends += 1
    second = await ledger.open(call)
    rejected = Outcome("failed", failure=Failure(LLMErrorKind.SERVER, status=503))
    assert await ledger.close(call, second, rejected) == 0
    assert await ledger.close(call, second, rejected) is None
    hold = (await db.scalars(select(Reservation))).one()
    assert (hold.state, hold.actual_amount) == ("settled", 0)
    assert (await db.scalars(select(ChargeLink.event_id))).one() == first.attempt_id
    assert (await db.scalars(select(SpendEvent.event_id))).one() == first.attempt_id
    await _budget(db, Decimal(0))


@pytest.mark.parametrize(("rate", "source"), [(INPUT, "estimate"), (Decimal(0), "unknown")])
async def test_legacy_input_estimates_without_a_source_do_not_imply_free_usage(
    db: AsyncSession,
    priced_call: tuple[CallSpec, Route],
    rate: Decimal,
    source: str,
) -> None:
    spec, primary = priced_call
    ledger = PostgresLedger(TestSession)
    call = RouteCall(LogicalCall(), spec, replace(primary, input_price=rate), 10, 4, sends=1)
    ticket = await ledger.open(call)
    pending = await db.get_one(Attempt, ticket.attempt_id)
    pending.cost_source = None
    await db.commit()

    later = datetime.now(UTC) + LONGEST_CALL + timedelta(minutes=1)
    assert await ledger.reap(now=later) == 1
    assert await ledger.reap(now=later) == 0
    await db.refresh(pending)
    event = (await db.scalars(select(SpendEvent))).one()
    assert pending.cost_source == event.cost_source == source
    assert (event.event_id, event.tokens_in, event.cost_usd) == (ticket.attempt_id, 10, rate * 10)
    await _budget(db, rate * 10)


@pytest.mark.parametrize("company", [False, True])
async def test_a_timeout_is_posted_before_waiting_for_the_retry(
    db: AsyncSession,
    priced_call: tuple[CallSpec, Route],
    company: bool,
) -> None:
    spec, primary = priced_call
    if company:
        spec = CallSpec("memory_index", spec.tenant_id)
    ledger = PostgresLedger(TestSession)
    call = RouteCall(LogicalCall(), spec, primary, 10, 4, sends=1)
    first = await ledger.open(call)
    timeout = Failure(LLMErrorKind.TIMEOUT, "maybe", 504)
    await ledger.close(call, first, Outcome("failed", failure=timeout, final=False))
    cost = 10 * INPUT
    async with TestSession() as review:
        period = (await review.scalars(select(BudgetPeriod))).one()
        assert (period.held, period.posted) == (0, cost)
        if company:
            charge = (await review.scalars(select(CompanyCharge))).one()
            assert (charge.event_id, charge.amount_usd) == (first.attempt_id, cost)
        else:
            entry = await review.get_one(SpendEvent, (spec.tenant_id, first.attempt_id))
            assert (entry.cost_usd, entry.cost_source) == (cost, "estimate")
    call.sends += 1
    answer = await ledger.open(call)
    assert await ledger.close(call, answer, Outcome("success", Usage(10, 4))) == cost + ANSWER
    period = (await db.scalars(select(BudgetPeriod))).one()
    assert (period.held, period.posted) == (0, cost + ANSWER)
    assert (await db.scalars(select(Reservation))).one().actual_amount == cost + ANSWER


@pytest.mark.parametrize("remove", [False, True])
async def test_a_retry_uses_the_current_limit_and_preserves_prior_spend(
    db: AsyncSession, priced_call: tuple[CallSpec, Route], remove: bool
) -> None:
    spec, route = priced_call
    ledger = PostgresLedger(TestSession)

    async def set_limit(cap: Decimal | None) -> None:
        async with TestSession.begin() as session:
            tenant = await session.get_one(Tenant, spec.tenant_id)
            tenant.limits = {} if cap is None else {"monthly_spend_limit": str(cap)}

    await set_limit(ANSWER if remove else None)
    call = RouteCall(LogicalCall(), spec, route, 10, 4, sends=1)
    first = await ledger.open(call)
    timeout = Failure(LLMErrorKind.TIMEOUT, "maybe", 504)
    await ledger.close(call, first, Outcome("failed", failure=timeout, final=False))
    await set_limit(None if remove else ANSWER)
    call.sends += 1
    total = 10 * INPUT + ANSWER
    if remove:
        await ledger.close(call, await ledger.open(call), Outcome("success", Usage(10, 4)))
        await set_limit(total)
    else:
        with pytest.raises(BudgetExceeded):
            await ledger.open(call)
        await ledger.abandon(call, Failure(LLMErrorKind.BUDGET))
        await set_limit(total)
        fresh = RouteCall(LogicalCall(), spec, route, 10, 4, sends=1)
        await ledger.close(fresh, await ledger.open(fresh), Outcome("success", Usage(10, 4)))
    with pytest.raises(BudgetExceeded):
        await ledger.open(RouteCall(LogicalCall(), spec, route, 1, 0, sends=1))
    await _budget(db, total)


async def test_a_failed_settlement_cannot_turn_the_previous_send_into_an_unsent_retry(
    db: AsyncSession, priced_call: tuple[CallSpec, Route]
) -> None:
    class Interrupted(PostgresLedger):
        async def close(self, call: RouteCall, ticket: Ticket, outcome: Outcome) -> None:
            raise OSError("정산 저장 중 연결이 끊겼습니다.")

    async def send() -> None:
        raise httpx.ReadTimeout("응답 시간 초과")

    guard = GatewayGuard.of(*priced_call, Interrupted(TestSession), sleep=no_wait)
    with pytest.raises(ContractError, match="unconfirmed"):
        await guard.send(send, input_tokens=10, measure=lambda _: None)
    await _budget(db, 10 * INPUT)
    charge = (await db.scalars(select(SpendEvent))).one()
    assert (charge.tokens_in, charge.tokens_out, charge.cost_source) == (10, 0, "estimate")
