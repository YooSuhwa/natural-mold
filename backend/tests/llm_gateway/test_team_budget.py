"""An active team's fixed quote bounds the whole request, including its system prompt."""

from dataclasses import replace
from decimal import Decimal

import pytest
from langchain_core.messages import AIMessage, HumanMessage, SystemMessage
from langchain_core.outputs import ChatGeneration, ChatResult
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.chat_recovery.fence import run_fence_scope
from app.config import settings
from app.llm_gateway.contracts import BudgetExceeded, CallSpec, ModelInput, Route, RouteCall, Ticket
from app.llm_gateway.guard import GatewayGuard
from app.llm_gateway.ledger import PostgresLedger
from app.models.agent import Agent
from app.models.conversation_run import ConversationRun
from app.models.execution_contract import Allocation, BudgetPeriod, Reservation
from app.models.model import Model
from app.models.spend_event import SpendEvent
from app.models.team import Delivery, Team
from app.services.execution_contract.identity import ContractError
from app.team.live import claim_next
from app.team.messages import send
from app.team.model_budget import team_input
from tests.authz import prepared_materialization_testkit as kit
from tests.conftest import TestSession
from tests.test_team_messages import setup


@pytest.mark.parametrize(
    ("window", "output_cap", "input_price", "output_price", "budget", "expected"),
    [
        pytest.param(1000, 100, "0.01", "0.01", "11", "11", id="small"),
        pytest.param(1000, 100, "0.01", "0.01", "10.99", "budget_exceeded", id="over-budget"),
        pytest.param(1000, None, "0.01", "0.01", "11", "unpriced", id="missing-output-limit"),
        pytest.param(200000, 128000, "0.000003", "0.000015", "2.52", "2.52", id="large-output"),
        pytest.param(1048576, 8192, "0.0000001", "0.0000004", "1", "0.1081344", id="low-price"),
    ],
)
async def test_team_quote_covers_the_prompt_and_spends_once(
    db: AsyncSession,
    monkeypatch: pytest.MonkeyPatch,
    window: int,
    output_cap: int | None,
    input_price: str,
    output_price: str,
    budget: str,
    expected: str,
) -> None:
    monkeypatch.setattr(settings, "team_messaging_enabled", True)
    monkeypatch.setattr(settings, "team_messaging_budget", Decimal(budget))
    root, sender, _ = await setup(db)
    fence = root.fence
    ctx = fence.tenant
    monkeypatch.setattr(settings, "execution_contract_mode", "enforce")
    monkeypatch.setattr(settings, "execution_contract_trials", {ctx.tenant_id: [ctx.org_id]})
    team = await db.get_one(Team, root.team_id)
    team.budget = Decimal(budget)
    run = await db.get_one(ConversationRun, fence.run_id)
    agent = await db.get_one(Agent, run.agent_id)
    model = await db.get_one(Model, agent.model_id)
    model.context_window, model.max_output_tokens = window, output_cap
    model.cost_per_input_token = Decimal(input_price)
    model.cost_per_output_token = Decimal(output_price)
    await send(db, sender, "report", "report", "조사 결과", to=root.task_id)
    await db.commit()
    spec = CallSpec("chat", ctx.tenant_id, ctx.org_id, ctx.user_id, agent.id, run.id)
    route = Route(
        model.provider,
        model.model_name,
        "",
        model_id=model.id,
        input_price=model.cost_per_input_token,
        output_price=model.cost_per_output_token,
        max_output_tokens=output_cap,
    )
    requests: list[tuple[int, int]] = []

    class ObservedLedger(PostgresLedger):
        async def open(self, call: RouteCall) -> Ticket:
            requests.append((call.input_tokens, call.output_tokens))
            return await super().open(call)

    guard = GatewayGuard.of(spec, route, ObservedLedger(TestSession))
    sent = []

    async def reply() -> ChatResult:
        sent.append("done")
        message = AIMessage(
            "완료", usage_metadata={"input_tokens": 3, "output_tokens": 2, "total_tokens": 5}
        )
        return ChatResult(generations=[ChatGeneration(message=message)])

    with run_fence_scope(fence):
        if expected in {"unpriced", "budget_exceeded"}:
            with pytest.raises(ContractError, match=expected):
                await claim_next(fence)
            assert not await db.scalar(select(Reservation.reservation_id))
            assert not await db.scalar(select(Delivery.id))
            return
        incoming = await claim_next(fence)
        assert incoming and output_cap
        question = HumanMessage("자료를 요약해 주세요.")
        long_prompt = ModelInput([SystemMessage("안내문 " * 1800), question], {})
        with team_input(fence, frozenset(incoming)):
            if window == 1000:
                with pytest.raises(BudgetExceeded, match="team"):
                    await guard.send(reply, call=long_prompt)
                assert not sent
                with monkeypatch.context() as scripted:
                    kit.meter_scripted_team(scripted, window + 1, 2)
                    over = kit.GuardedScriptedModel(responses=[AIMessage("over")])
                    over._guard = guard
                    with pytest.raises(BudgetExceeded, match="team"):
                        await over.ainvoke([question])
                await guard.send(reply, call=ModelInput([question], {}))
                full = replace(guard, spec=replace(spec, max_output_tokens=output_cap))
                with pytest.raises(BudgetExceeded, match="team"):
                    await full.send(reply, input_tokens=window)
            else:
                await guard.send(reply, call=long_prompt)

    assert requests[0][0] > 1000
    assert requests[0][1] == min(8192, output_cap)
    assert sent == ["done"]
    charge = 3 * Decimal(input_price) + 2 * Decimal(output_price)
    async with TestSession() as check:
        hold = (await check.scalars(select(Reservation))).one()
        receipt = (await check.scalars(select(Delivery))).one()
        assert receipt.reservation_id == hold.reservation_id
        assert hold.max_amount == Decimal(expected)
        event = (await check.scalars(select(SpendEvent))).one()
        assert (event.cost_usd, event.tokens_in, event.tokens_out) == (charge, 3, 2)
        periods = (
            await check.execute(
                select(Allocation, BudgetPeriod)
                .join(BudgetPeriod, BudgetPeriod.period_id == Allocation.period_id)
                .where(Allocation.reservation_id == hold.reservation_id)
            )
        ).all()
        assert periods
        for allocation, period in periods:
            assert allocation.allocated == Decimal(expected)
            assert allocation.drawn == charge
            assert period.held == Decimal(expected) - charge
