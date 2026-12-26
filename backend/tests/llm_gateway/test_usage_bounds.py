"""A broken token report from a model server must never lower what was already spent."""

from collections.abc import AsyncIterator
from decimal import Decimal
from typing import Any

import pytest
from langchain_core.messages import AIMessage, AIMessageChunk, HumanMessage
from langchain_core.outputs import ChatGeneration, ChatGenerationChunk, ChatResult
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.chat_recovery.fence import run_fence_scope
from app.llm_gateway.contracts import (
    CallSpec,
    LogicalCall,
    ModelInput,
    Outcome,
    Route,
    RouteCall,
    Usage,
)
from app.llm_gateway.guard import GatewayGuard, usage_of
from app.llm_gateway.ledger import PostgresLedger
from app.models.execution_contract import Allocation, BudgetPeriod, Reservation
from app.models.spend_event import SpendEvent
from app.services.execution_contract.identity import ContractError
from app.team.live import claim_next
from app.team.messages import TeamSession
from app.team.model_budget import team_input
from tests.conftest import TestSession
from tests.llm_gateway.test_settlement import priced_call as priced_call
from tests.llm_gateway.test_team_pending_spend import _delivery
from tests.test_team_runtime import priced as priced

LARGEST = 2**31 - 1
BROKEN = [
    pytest.param({"output_tokens": -1000}, id="negative-output"),
    pytest.param({"input_tokens": -1}, id="negative-input"),
    pytest.param({"input_token_details": {"cache_read": -5}}, id="negative-cache-read"),
    pytest.param({"input_token_details": {"cache_creation": -5}}, id="negative-cache-write"),
    pytest.param(
        {"input_token_details": {"ephemeral_5m_input_tokens": 5, "ephemeral_1h_input_tokens": -6}},
        id="negative-ephemeral-cache",
    ),
    pytest.param({"output_tokens": LARGEST + 1}, id="above-the-column"),
    pytest.param({"output_tokens": True}, id="not-a-count"),
]


def _usage(changed: dict[str, Any]) -> dict[str, Any]:
    return {"input_tokens": 200, "output_tokens": 4, "total_tokens": 204} | changed


def _message(kind: type, changed: dict[str, Any]) -> Any:
    message = kind("완료")
    message.usage_metadata = _usage(changed)
    return message


@pytest.mark.parametrize("changed", BROKEN)
def test_a_count_out_of_range_reads_as_unreported(changed: dict[str, Any]) -> None:
    assert usage_of(_message(AIMessage, changed)) is None


def test_the_limits_of_the_range_are_accepted() -> None:
    known = usage_of(_message(AIMessage, {"input_tokens": 0, "output_tokens": LARGEST}))
    assert known is not None
    assert (known.tokens_in, known.tokens_out) == (0, LARGEST)


async def _answer(guard: GatewayGuard, changed: dict[str, Any], streamed: bool) -> None:
    call = ModelInput([HumanMessage("자료를 요약해 주세요.")], {})
    if not streamed:

        async def reply() -> ChatResult:
            message = _message(AIMessage, changed)
            return ChatResult(generations=[ChatGeneration(message=message)])

        await guard.send(reply, call=call)
        return

    async def pieces() -> AsyncIterator[ChatGenerationChunk]:
        yield ChatGenerationChunk(message=_message(AIMessageChunk, changed))

    chunks = [chunk async for chunk in guard.stream(pieces, call=call)]
    assert chunks


@pytest.mark.parametrize("streamed", [False, True], ids=["reply", "stream"])
@pytest.mark.parametrize("changed", BROKEN)
async def test_a_chat_with_a_broken_report_pays_the_input_estimate(
    db: AsyncSession,
    priced_call: tuple[CallSpec, Route],
    changed: dict[str, Any],
    streamed: bool,
) -> None:
    spec, route = priced_call
    await _answer(GatewayGuard.of(spec, route, PostgresLedger(TestSession)), changed, streamed)

    assert route.input_price is not None
    event = (await db.scalars(select(SpendEvent))).one()
    assert event.tokens_in
    estimate = event.tokens_in * route.input_price
    assert (event.tokens_out, event.cost_usd, event.cost_source) == (0, estimate, "estimate")
    periods = (await db.scalars(select(BudgetPeriod))).all()
    assert periods and all((p.held, p.posted) == (0, estimate) for p in periods)


@pytest.mark.parametrize("streamed", [False, True], ids=["reply", "stream"])
async def test_a_team_reservation_is_not_refunded_by_a_broken_report(
    db: AsyncSession, priced: list[TeamSession], streamed: bool
) -> None:
    fence = priced[0].fence
    _, _, spec, route = await _delivery(db, priced)
    guard = GatewayGuard.of(spec, route, PostgresLedger(TestSession))
    with run_fence_scope(fence):
        incoming = await claim_next(fence)
        assert incoming
        with team_input(fence, frozenset(incoming)):
            await _answer(guard, {"output_tokens": -1000}, streamed)

    async with TestSession() as check:
        event = (await check.scalars(select(SpendEvent))).one()
        hold = (await check.scalars(select(Reservation))).one()
        periods = (
            await check.execute(
                select(Allocation, BudgetPeriod)
                .join(BudgetPeriod, BudgetPeriod.period_id == Allocation.period_id)
                .where(Allocation.reservation_id == hold.reservation_id)
            )
        ).all()
    assert event.tokens_in
    estimate = event.tokens_in * Decimal("0.01")
    assert (event.tokens_out, event.cost_usd) == (0, estimate)
    assert periods
    for allocation, period in periods:
        assert allocation.drawn == estimate
        assert period.held == hold.max_amount - estimate


async def test_a_team_ledger_refuses_a_negative_amount(
    db: AsyncSession, priced: list[TeamSession]
) -> None:
    fence = priced[0].fence
    _, _, spec, route = await _delivery(db, priced)
    ledger = PostgresLedger(TestSession)
    with run_fence_scope(fence):
        incoming = await claim_next(fence)
        assert incoming
        with team_input(fence, frozenset(incoming)):
            call = RouteCall(LogicalCall(), spec, route, 200, 100, sends=1)
            ticket = await ledger.open(call)
            with pytest.raises(ContractError, match="invalid_amount"):
                await ledger.close(call, ticket, Outcome("success", Usage(200, -1000)))

    async with TestSession() as check:
        assert (await check.scalars(select(SpendEvent))).all() == []
