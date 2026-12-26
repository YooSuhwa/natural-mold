"""A team's pending and final receipts must share the same fixed quote."""

from dataclasses import replace
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any

import httpx
import pytest
from langchain.agents import create_agent
from langchain_core.messages import AIMessage, HumanMessage
from langchain_core.outputs import ChatResult
from langgraph.checkpoint.memory import InMemorySaver
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.agent_runtime.run_metrics import RunMetricsAccumulator
from app.agent_runtime.runtime_config import AgentConfig
from app.agent_runtime.spend_callback import SpendCallback
from app.chat_recovery.fence import run_fence_scope
from app.llm_gateway.attempts import Limits
from app.llm_gateway.contracts import (
    BudgetExceeded,
    CallSpec,
    Failure,
    LLMErrorKind,
    LogicalCall,
    Outcome,
    Route,
    RouteCall,
    Usage,
)
from app.llm_gateway.guard import GatewayGuard
from app.llm_gateway.ledger import LONGEST_CALL, PostgresLedger
from app.models.agent import Agent
from app.models.conversation_run import ConversationRun
from app.models.execution_contract import Allocation, BudgetPeriod, ChargeLink, Reservation
from app.models.model import Model
from app.models.spend_event import SpendEvent
from app.services.conversation_run_metrics_service import persist_run_metrics_and_usage
from app.team.live import TeamModelMiddleware, claim_next
from app.team.messages import TeamSession, send
from app.team.model_budget import team_input
from app.tenancy.checkpoint_audit import run_configurable
from tests.authz import prepared_materialization_testkit as kit
from tests.conftest import TestSession
from tests.test_team_runtime import priced as priced


async def _delivery(
    db: AsyncSession, priced: list[TeamSession]
) -> tuple[ConversationRun, Model, CallSpec, Route]:
    root, child, _ = priced
    fence = root.fence
    ctx = fence.tenant
    run = await db.get_one(ConversationRun, fence.run_id)
    agent = await db.get_one(Agent, run.agent_id)
    model = await db.get_one(Model, agent.model_id)
    await send(db, child, "team-input", "report", "새 자료", to=root.task_id)
    await db.commit()
    spec = CallSpec("chat", ctx.tenant_id, ctx.org_id, ctx.user_id, agent.id, run.id)
    route = Route(
        model.provider,
        model.model_name,
        "",
        model_id=model.id,
        max_output_tokens=100,
        input_price=model.cost_per_input_token,
        output_price=model.cost_per_output_token,
    )
    return run, model, spec, route


@pytest.mark.parametrize(
    ("first", "tokens", "allowed", "amounts"),
    [
        pytest.param("timeout", 600, False, [6], id="pending-over-quote"),
        pytest.param("timeout", 500, True, [5, 6], id="pending-exact-quote"),
        pytest.param("timeout", 200, True, [2, 3], id="pending-partial"),
        pytest.param("free-input", 200, True, [0, 1], id="pending-free-input"),
        pytest.param("connect", 1000, True, [11], id="unsent"),
    ],
)
async def test_team_accounts_for_uncertain_sends_before_another_send(
    db: AsyncSession,
    monkeypatch: pytest.MonkeyPatch,
    priced: list[TeamSession],
    first: str,
    tokens: int,
    allowed: bool,
    amounts: list[int],
) -> None:
    fence = priced[0].fence
    ctx = fence.tenant
    run, model, spec, route = await _delivery(db, priced)
    if first == "free-input":
        model.cost_per_input_token = Decimal(0)
        route = replace(route, input_price=Decimal(0))
        await db.commit()
    maximum = 1 if first == "free-input" else 11
    cfg = AgentConfig(
        model.provider,
        model.model_name,
        None,
        None,
        "",
        [],
        "test",
        org_context=ctx,
        user_id=str(ctx.user_id),
        agent_id=str(run.agent_id),
        model_id=str(model.id),
        cost_per_input_token=0.0 if first == "free-input" else 0.01,
        cost_per_output_token=0.01,
    )
    kit.meter_scripted_team(monkeypatch, tokens, 100)
    started = []

    class Provider(kit.GuardedScriptedModel):
        def _generate(self, messages: Any, *args: Any, **kw: Any) -> ChatResult:
            started.append(tokens)
            if len(started) == 1:
                if first == "connect":
                    raise httpx.ConnectError("not connected")
                raise TimeoutError("no answer")
            return super()._generate(messages, *args, **kw)

    chat = Provider(responses=[AIMessage("완료")])
    chat._guard = GatewayGuard.of(
        spec, route, PostgresLedger(TestSession), limits=Limits(first_delay=0)
    )
    graph = create_agent(chat, middleware=[TeamModelMiddleware()], checkpointer=InMemorySaver())
    metrics = RunMetricsAccumulator(started_at=None)
    cfg_run = run_configurable(str(fence.conversation_id), fence.run_id, ctx.tenant_id)

    async def invoke() -> None:
        await graph.ainvoke(
            {"messages": [HumanMessage("내용을 요약해 주세요.")]},
            {"configurable": cfg_run, "callbacks": [SpendCallback(cfg, {}, metrics)]},
            durability="sync",
        )

    with run_fence_scope(fence):
        if allowed:
            await invoke()
            snapshot = metrics.finalize("completed")
            for _ in range(2):
                await persist_run_metrics_and_usage(
                    db, run=run, snapshot=snapshot, model_name=model.model_name
                )
                await db.commit()
        else:
            with pytest.raises(BudgetExceeded, match="team"):
                await invoke()

    assert len(started) == (2 if allowed else 1)
    async with TestSession() as check:
        hold = (await check.scalars(select(Reservation))).one()
        events = list(await check.scalars(select(SpendEvent)))
        assert hold.max_amount == maximum
        assert all(e.cost_usd is not None for e in events)
        assert sorted(e.cost_usd for e in events if e.cost_usd is not None) == amounts
        assert set(await check.scalars(select(Allocation.drawn))) == {sum(amounts)}
        if allowed:
            assert hold.state == "settled" and hold.actual_amount == sum(amounts)
            assert set(await check.scalars(select(Allocation.released))) == {maximum - sum(amounts)}
            assert set(await check.scalars(select(BudgetPeriod.held))) == {0}
            assert set(await check.scalars(select(ChargeLink.event_id))) == {
                e.event_id for e in events
            }


async def test_team_recovery_isolated_from_another_ledger(
    db: AsyncSession, priced: list[TeamSession]
) -> None:
    fence = priced[0].fence
    _, model, spec, route = await _delivery(db, priced)
    replacement = Model(
        provider=model.provider,
        model_name=model.model_name,
        display_name="other",
        context_window=1000,
        max_output_tokens=100,
        cost_per_input_token=model.cost_per_input_token,
        cost_per_output_token=model.cost_per_output_token,
    )
    db.add(replacement)
    await db.commit()
    alternate = replace(route, model_id=replacement.id, model_name=replacement.model_name)
    ledger = PostgresLedger(TestSession)
    call = RouteCall(LogicalCall(), spec, route, 200, 100, sends=1)
    with run_fence_scope(fence):
        inputs = await claim_next(fence)
        assert inputs
        with team_input(fence, frozenset(inputs)):
            with pytest.raises(BudgetExceeded, match="team"):
                await ledger.open(RouteCall(LogicalCall(), spec, alternate, 200, 100, sends=1))
            first = await ledger.open(call)
            with pytest.raises(BudgetExceeded, match="team"):
                await ledger.open(RouteCall(LogicalCall(), spec, route, 200, 100, sends=1))
            other = RouteCall(
                LogicalCall(),
                replace(spec, purpose="moderation", run_id=None),
                route,
                2,
                0,
                sends=1,
            )
            extra = await ledger.open(other)
            assert other.spec.team_reservation_id is None
            assert await ledger.close(other, extra, Outcome("success", Usage(2))) == Decimal("0.02")
            failure = Failure(LLMErrorKind.TIMEOUT, "maybe")
            await ledger.close(call, first, Outcome("failed", failure=failure, final=False))
            call.sends += 1
            last = await ledger.open(call)
    stale = datetime.now(UTC) + LONGEST_CALL + timedelta(minutes=1)
    assert await ledger.reap(now=stale) == 1
    assert await ledger.reap(now=stale) == 0
    assert await ledger.close(call, last, Outcome("success", Usage(200, 100))) is None
    async with TestSession() as check:
        team = await check.get_one(Reservation, call.spec.team_reservation_id)
        separate = await check.get_one(Reservation, other.reservation_id)
        assert team.reservation_id != separate.reservation_id
        assert team.max_amount == 11 and separate.actual_amount == Decimal("0.02")
        assert set(
            await check.scalars(
                select(Allocation.drawn).filter_by(reservation_id=team.reservation_id)
            )
        ) == {4}
        rows = await check.scalars(select(SpendEvent))
        assert {e.event_id: e.cost_usd for e in rows} == {
            first.attempt_id: Decimal(2),
            last.attempt_id: Decimal(2),
            extra.attempt_id: Decimal("0.02"),
        }
