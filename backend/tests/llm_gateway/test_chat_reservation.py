from decimal import Decimal

import pytest
from fastapi import FastAPI
from httpx import AsyncClient
from langchain_core.messages import HumanMessage
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.agent_runtime.runtime.gateway_chat import chat_guard
from app.config import settings
from app.llm_gateway.attempts import Limits
from app.llm_gateway.contracts import BudgetExceeded, CallSpec, ModelInput, Route, Usage
from app.models.execution_contract import Reservation
from app.models.spend_event import SpendEvent
from tests.authz.e01_support import add_agent
from tests.authz.e09_support import acting_as
from tests.authz.h03_support import ME, TEST_ORG_ID, TEST_TENANT_ID, TEST_USER_ID, seed_world
from tests.authz.h06_support import fresh_limits as fresh_limits
from tests.authz.h06_support import set_member_limit
from tests.conftest import TestSession

pytestmark = pytest.mark.usefixtures("fresh_limits")


@pytest.fixture
async def chat(db: AsyncSession, monkeypatch: pytest.MonkeyPatch) -> tuple[CallSpec, Route]:
    monkeypatch.setattr("app.database.async_session", TestSession)
    await seed_world(db)
    agent = await add_agent(db)
    spec = CallSpec("chat", TEST_TENANT_ID, TEST_ORG_ID, TEST_USER_ID, agent.id)
    route = Route(
        "openai",
        "sample",
        "",
        model_id=agent.model_id,
        input_price=Decimal(0),
        output_price=Decimal("0.0001"),
        max_output_tokens=128_000,
    )
    return spec, route


async def test_chat_reservation_is_visible_until_settlement_and_observe_keeps_accounting(
    db: AsyncSession,
    chat: tuple[CallSpec, Route],
    client: AsyncClient,
    test_app: FastAPI,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    await set_member_limit(db, TEST_USER_ID, "0.8192")
    call = ModelInput([HumanMessage("요약해 줘")], {})

    async def balance() -> tuple[Decimal, Decimal, Decimal]:
        with acting_as(test_app, ME, TEST_ORG_ID):
            response = await client.get("/api/me/usage-limits")
        assert response.status_code == 200
        [month] = response.json()["periods"]
        return Decimal(month["held"]), Decimal(month["used"]), Decimal(month["remaining"])

    async def answer() -> str:
        held, _, available = await balance()
        assert held == Decimal("0.8192") and available == 0
        assert "max_tokens" not in call.options
        return "완료"

    async def refused() -> str:
        pytest.fail("예약 잔액이 부족한 호출이 공급자에 도달했습니다.")

    guard = chat_guard(*chat, limits=Limits())
    assert await guard.send(answer, call=call, measure=lambda _: Usage(10, 4)) == "완료"
    assert await balance() == (0, Decimal("0.0004"), Decimal("0.8188"))
    with pytest.raises(BudgetExceeded):
        await guard.send(refused, call=call)
    with monkeypatch.context() as observe:
        observe.setattr(settings, "llm_gateway_reserve", "observe")
        allowed = chat_guard(*chat, limits=Limits())
        await allowed.send(answer, call=call, measure=lambda _: Usage(10, 8))
    with pytest.raises(BudgetExceeded):
        await chat_guard(*chat, limits=Limits()).send(refused, call=call)
    assert await balance() == (0, Decimal("0.0012"), Decimal("0.8180"))


async def test_ledger_failure_blocks_the_send_until_reservations_work_again(
    db: AsyncSession, chat: tuple[CallSpec, Route], monkeypatch: pytest.MonkeyPatch
) -> None:
    from unittest.mock import AsyncMock

    from app.services.execution_contract import periods

    await set_member_limit(db, TEST_USER_ID, "0.01")
    guard = chat_guard(*chat, limits=Limits())
    call = ModelInput([HumanMessage("보고서")], {"max_tokens": 100})

    async def unreachable() -> str:
        pytest.fail("비용을 예약하지 못한 호출이 공급자에 도달했습니다.")

    with monkeypatch.context() as interrupted:
        interrupted.setattr(periods, "try_hold", AsyncMock(side_effect=OSError("ledger offline")))
        with pytest.raises(OSError, match="ledger offline"):
            await guard.send(unreachable, call=call)
    async with TestSession() as check:
        assert await check.scalar(select(Reservation)) is None
        assert await check.scalar(select(SpendEvent)) is None

    async def resumed() -> str:
        async with TestSession() as check:
            assert await check.scalar(select(Reservation.max_amount)) == Decimal("0.01")
        return "복구됨"

    result = await guard.send(resumed, call=call, measure=lambda _: Usage(5, 8))
    assert result == "복구됨" and call.options["max_tokens"] == 100
    async with TestSession() as check:
        hold = (await check.scalars(select(Reservation))).one()
        assert (hold.state, hold.actual_amount) == ("settled", Decimal("0.0008"))
        event = (await check.scalars(select(SpendEvent))).one()
        assert (event.cost_usd, event.cost_source) == (Decimal("0.0008"), "catalog")
