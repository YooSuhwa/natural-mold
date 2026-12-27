from __future__ import annotations

from decimal import Decimal
from typing import Any

import httpx
import pytest
from langchain_core.language_models import BaseChatModel
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.llm_gateway.contracts import CallSpec
from app.llm_gateway.guard import GatewayGuard
from app.llm_gateway.ledger import PostgresLedger
from app.llm_gateway.middleware import invoke_with_fallback
from app.models.execution_contract import Attempt, ExecutionRequest, Reservation
from app.models.spend_event import SpendEvent
from app.models.token_usage import TokenUsage
from app.services.analytics.spend import receipt_price
from tests.conftest import TestSession, make_model
from tests.llm_gateway.fakes import MODELS, Provider, model, no_wait, route
from tests.llm_gateway.test_attempts import LONG, QUOTA, WRONG
from tests.llm_gateway.test_send_authorization import running as running


@pytest.mark.parametrize(
    ("failure", "kind"),
    [
        (401, "auth"),
        (403, "auth"),
        (404, "model_gone"),
        (QUOTA, "quota"),
        (WRONG, "bad_request"),
        (LONG, "context"),
    ],
)
async def test_rejected_route_releases_its_reservation_and_keeps_the_switch_reason(
    db: AsyncSession,
    running: CallSpec,
    monkeypatch: pytest.MonkeyPatch,
    failure: Any,
    kind: str,
) -> None:
    primary = await make_model(db, model_name=MODELS["openai"])
    backup = await make_model(db, provider="anthropic", model_name=MODELS["anthropic"])
    await db.commit()
    wire = Provider(failure, "예비 모델의 답").install(monkeypatch)
    ledger = PostgresLedger(TestSession)

    def candidate(provider: str, item: Any) -> BaseChatModel:
        chosen = route(
            provider,
            model_id=item.id,
            input_price=Decimal("0.003"),
            output_price=Decimal("0.01"),
        )
        return model(
            provider,
            ledger,
            spec=running,
            route_=chosen,
            params={"context_window": 8_000 if item is primary else 200_000},
        )

    async def ask(selected: BaseChatModel) -> str:
        return (await selected.ainvoke("재고를 확인해 주세요.")).text

    answer = await invoke_with_fallback(
        candidate("openai", primary), [candidate("anthropic", backup)], ask
    )
    assert answer == "예비 모델의 답"
    assert wire.hosts == ["openai.example.test", "anthropic.example.test"]
    [request] = (await db.scalars(select(ExecutionRequest))).all()
    assert request.state == "succeeded"
    attempts = await db.scalars(select(Attempt).where(Attempt.request_id == request.request_id))
    by_model = {attempt.model_id: attempt for attempt in attempts}
    refused = by_model[primary.id]
    assert refused.outcome == "failed" and refused.error_kind == kind
    assert refused.lost_amount is None and refused.ended_at is not None
    success = by_model[backup.id]
    assert success.outcome == "success" and success.error_kind is None
    holds = {hold.effect_id: hold for hold in await db.scalars(select(Reservation))}
    assert holds[refused.effect_id].state == "released"
    assert holds[success.effect_id].state == "settled"
    [charge] = (await db.scalars(select(SpendEvent))).all()
    assert (charge.model_id, charge.cost_source) == (backup.id, "catalog")
    assert charge.cost_usd == holds[success.effect_id].actual_amount == Decimal("0.07")


@pytest.mark.parametrize(
    ("failure", "estimate"),
    [
        (httpx.ConnectError, False),
        (503, False),
        (403, False),
        (429, False),
        (httpx.ReadError, True),
        (httpx.ReadTimeout, True),
        (504, True),
    ],
)
@pytest.mark.parametrize(
    ("rate", "amount", "source"),
    [
        pytest.param(Decimal("0.003"), Decimal("0.111"), "estimate", id="paid"),
        pytest.param(Decimal(0), Decimal(0), "estimate", id="free"),
        pytest.param(None, None, "unknown", id="unpriced"),
    ],
)
async def test_only_a_possible_provider_send_charges_the_input_estimate(
    db: AsyncSession,
    running: CallSpec,
    failure: int | type[httpx.TransportError],
    estimate: bool,
    rate: Decimal | None,
    amount: Decimal | None,
    source: str,
) -> None:
    primary = await make_model(db, model_name=MODELS["openai"])
    await db.commit()
    target = route(model_id=primary.id, input_price=rate, output_price=Decimal("0.01"))
    guard = GatewayGuard.of(running, target, PostgresLedger(TestSession), sleep=no_wait)
    request = httpx.Request("POST", "https://openai.example.test/v1/chat/completions")

    async def unavailable() -> None:
        if isinstance(failure, int):
            httpx.Response(failure, request=request).raise_for_status()
        else:
            raise failure("중단", request=request)

    with pytest.raises(httpx.HTTPError):
        await guard.send(unavailable, input_tokens=37, measure=lambda _: None)
    [hold] = (await db.scalars(select(Reservation))).all()
    attempts = (await db.scalars(select(Attempt))).all()
    assert attempts and all(item.ended_at and item.outcome == "failed" for item in attempts)
    charges = (
        await db.execute(
            select(SpendEvent, receipt_price())
            .select_from(SpendEvent)
            .outerjoin(TokenUsage, TokenUsage.id == SpendEvent.usage_id)
        )
    ).all()
    if estimate:
        assert hold.state == "settled"
        assert {row.event_id for row, _ in charges} == {item.attempt_id for item in attempts}
        booked = amount if amount is not None else Decimal(0)
        for item in attempts:
            assert (item.lost_amount, item.cost_source) == (booked, source)
        for row, displayed in charges:
            assert (row.tokens_in, row.tokens_out, row.cost_source) == (37, 0, source)
            assert (row.cost_usd, displayed) == (booked, amount)
        assert hold.actual_amount == booked * len(attempts)
    else:
        assert not charges
        assert hold.state == "released"
        assert all(item.lost_amount is None and item.cost_source is None for item in attempts)


@pytest.mark.parametrize("cancelled", [False, True])
@pytest.mark.parametrize(
    ("prefix", "tokens_out", "cost"),
    [("재고가", 3, "0.048"), ("재고", 2, "0.038")],
)
async def test_partial_stream_charges_only_the_input_and_the_characters_delivered(
    db: AsyncSession,
    running: CallSpec,
    monkeypatch: pytest.MonkeyPatch,
    cancelled: bool,
    prefix: str,
    tokens_out: int,
    cost: str,
) -> None:
    import asyncio

    from app.agent_runtime.stream_retry_policy import PartialModelStreamError
    from tests.llm_gateway.fakes import Cut, Hang, frame

    primary = await make_model(db, model_name=MODELS["openai"])
    backup = await make_model(db, provider="anthropic", model_name=MODELS["anthropic"])
    await db.commit()
    wire = Provider(
        [frame(""), frame(prefix), frame("37"), Hang if cancelled else Cut],
        [frame("보내지 않은 예비 응답"), "[DONE]"],
    ).install(monkeypatch)
    ledger = PostgresLedger(TestSession)

    def candidate(provider: str, item: Any) -> BaseChatModel:
        target = route(
            provider,
            model_id=item.id,
            input_price=Decimal("0.003"),
            output_price=Decimal("0.01"),
        )
        return model(provider, ledger, spec=running, route_=target)

    received: list[str] = []

    async def read(selected: BaseChatModel) -> None:
        async for piece in selected.astream("재고"):
            received.append(piece.text)

    answer = invoke_with_fallback(
        candidate("openai", primary), [candidate("anthropic", backup)], read
    )
    if cancelled:
        async with asyncio.timeout(30):
            reader = asyncio.create_task(answer)
            await wire.reached.wait()
            reader.cancel()
            with pytest.raises(asyncio.CancelledError):
                await reader
    else:
        with pytest.raises(PartialModelStreamError):
            await answer

    assert "".join(received) == prefix + "37"
    assert wire.hosts == ["openai.example.test"]
    [attempt] = (await db.scalars(select(Attempt))).all()
    [hold] = (await db.scalars(select(Reservation))).all()
    [charge] = (await db.scalars(select(SpendEvent))).all()
    assert attempt.outcome == ("cancelled" if cancelled else "failed")
    assert attempt.model_id == charge.model_id == primary.id
    assert (attempt.tokens_in, attempt.tokens_out) == (6, tokens_out)
    assert (charge.tokens_in, charge.tokens_out, charge.cost_source) == (6, tokens_out, "estimate")
    assert hold.state == "settled"
    assert hold.actual_amount == charge.cost_usd == Decimal(cost)
