import asyncio
from decimal import Decimal
from typing import Any
from uuid import uuid4

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.agent_runtime.stream_retry_policy import PartialModelStreamError
from app.llm_gateway import receipts
from app.llm_gateway.contracts import CallSpec
from app.llm_gateway.ledger import PostgresLedger
from app.models.execution_contract import Attempt, Reservation
from app.models.spend_event import SpendEvent
from tests.conftest import TestSession, make_model
from tests.llm_gateway.fakes import MODELS, Cut, Hang, Provider, frame, model, route
from tests.llm_gateway.test_send_authorization import running as running


@pytest.mark.parametrize("ending", ["success", "failed", "cancelled"])
@pytest.mark.parametrize(
    ("input_price", "output_price", "reported", "complete", "partial", "cost"),
    [
        pytest.param("0.003", "0.01", None, "catalog", "estimate", "0.038", id="priced"),
        pytest.param("0", "0", None, "catalog", "estimate", "0", id="free"),
        pytest.param(None, None, None, "unknown", "unknown", None, id="no-rates"),
        pytest.param(None, "0.01", None, "unknown", "unknown", None, id="no-input-rate"),
        pytest.param("0.003", None, None, "unknown", "unknown", None, id="no-output-rate"),
        pytest.param("0.003", "0.01", "0.0123", "provider", "provider", "0.0123", id="reported"),
        pytest.param("0.003", "0.01", "0", "provider", "provider", "0", id="reported-free"),
        pytest.param(
            None, None, "0.0123", "provider", "provider", "0.0123", id="reported-no-rates"
        ),
    ],
)
async def test_stream_preserves_the_price_source(
    db: AsyncSession,
    running: CallSpec,
    monkeypatch: pytest.MonkeyPatch,
    ending: str,
    input_price: str | None,
    output_price: str | None,
    reported: str | None,
    complete: str,
    partial: str,
    cost: str | None,
) -> None:
    primary = await make_model(db, model_name=MODELS["openai"])
    await db.commit()
    target = route(
        model_id=primary.id,
        input_price=Decimal(input_price) if input_price is not None else None,
        output_price=Decimal(output_price) if output_price is not None else None,
    )
    usage: dict[str, Any] = {"prompt_tokens": 6, "completion_tokens": 2, "total_tokens": 8}
    if reported is not None:
        usage["cost"] = reported
    last = {"success": "[DONE]", "failed": Cut, "cancelled": Hang}[ending]
    billed = frame() | {"choices": [], "usage": usage}
    wire = Provider([frame("재고37"), billed, last]).install(monkeypatch)
    selected = model(ledger=PostgresLedger(TestSession), spec=running, route_=target)
    received: list[str] = []
    run_id = uuid4()

    async def read() -> None:
        async for piece in selected.astream("재고", config={"run_id": run_id}):
            received.append(piece.text)

    receipt = receipts.start(run_id)
    try:
        if ending == "cancelled":
            async with asyncio.timeout(30):
                reader = asyncio.create_task(read())
                await wire.reached.wait()
                reader.cancel()
                with pytest.raises(asyncio.CancelledError):
                    await reader
        elif ending == "failed":
            with pytest.raises(PartialModelStreamError):
                await read()
        else:
            await read()
    finally:
        receipt.active = False

    assert "".join(received) == "재고37"
    [attempt] = (await db.scalars(select(Attempt))).all()
    [event] = (await db.scalars(select(SpendEvent))).all()
    [hold] = (await db.scalars(select(Reservation))).all()
    assert attempt.outcome == ending
    assert (event.tokens_in, event.tokens_out) == (6, 2)
    expected = complete if ending == "success" else partial
    assert (attempt.cost_source, event.cost_source) == (expected, expected)
    assert receipt.charge is not None and receipt.charge.event_id == event.event_id
    assert receipt.charge.cost_usd == (float(cost) if cost is not None else None)
    assert hold.state == "settled"
    assert hold.actual_amount == event.cost_usd == Decimal(cost or "0")
