from __future__ import annotations

import asyncio
from dataclasses import replace
from decimal import Decimal
from typing import Any
from uuid import uuid4, uuid5

import pytest
from fastapi import Request
from langchain.agents import create_agent
from langchain_core.messages import HumanMessage
from langgraph.checkpoint.memory import InMemorySaver
from sqlalchemy import select, update

from app.agent_runtime.agent_stream_hooks import _hook_ctx_for_agent, _hook_result_from_usage
from app.agent_runtime.prepared_run_inputs import OwnedModel
from app.agent_runtime.run_metrics import RunMetricsAccumulator
from app.agent_runtime.runtime_config import AgentConfig
from app.agent_runtime.spend_callback import PreparedUsage, SpendCallback
from app.authz.org_context import OrgContext
from app.chat_recovery import fence
from app.config import settings
from app.database import tenant_session
from app.dependencies import CurrentUser
from app.hooks.builtin.spend_hook import SpendHook, spend_queue
from app.llm_gateway.contracts import (
    BudgetExceeded,
    LogicalCall,
    Outcome,
    RouteCall,
    Usage,
)
from app.models.conversation import Conversation
from app.models.conversation_run import ConversationRun
from app.models.execution_contract import Allocation, Reservation
from app.models.model import Model
from app.models.spend_event import SpendEvent
from app.models.team import Delivery, Message
from app.models.token_usage import TokenUsage
from app.routers.conversation_crud import delete_conversation
from app.services.conversation_run_metrics_service import persist_run_metrics_and_usage
from app.team.live import TeamModelMiddleware
from app.team.messages import send
from app.tenancy.checkpoint_audit import run_configurable
from tests.integration.test_llm_gateway_ledger import (
    PRICE_IN,
    PRICE_OUT,
    Company,
)
from tests.integration.test_llm_gateway_ledger import company as company
from tests.integration.test_llm_gateway_ledger import lab as lab
from tests.integration.test_team_messages import _start
from tests.llm_gateway.fakes import Provider, frame, model

COST = 10 * PRICE_IN + 4 * PRICE_OUT


def _context(company: Company) -> OrgContext:
    spec = company.spec
    assert spec.org_id and spec.user_id
    return OrgContext(spec.org_id, spec.tenant_id, spec.user_id)


def _cfg(company: Company) -> AgentConfig:
    return AgentConfig(
        "openai",
        "gpt-4o-mini",
        None,
        None,
        "",
        [],
        "test",
        org_context=_context(company),
        user_id=str(company.spec.user_id),
        agent_id=str(company.spec.agent_id),
        model_id=str(company.route.model_id),
        cost_per_input_token=0.10,
        cost_per_output_token=0.20,
    )


@pytest.mark.parametrize("streamed", [False, True])
@pytest.mark.parametrize("prepared", [False, True])
async def test_chat_uses_the_booked_event_for_metrics_and_skips_legacy_spend(
    company: Company, monkeypatch: pytest.MonkeyPatch, streamed: bool, prepared: bool
) -> None:
    legacy = []

    async def record(entry: Any) -> None:
        legacy.append(entry)

    monkeypatch.setattr(spend_queue, "add", record)
    end = frame()
    end["choices"][0]["finish_reason"] = "stop"
    usage = {"prompt_tokens": 10, "completion_tokens": 4, "total_tokens": 14}
    Provider(
        [frame("응답"), end, {**frame(), "choices": [], "usage": usage}] if streamed else "응답"
    ).install(monkeypatch)
    cfg = _cfg(company)
    ctx = _hook_ctx_for_agent(cfg)
    assert ctx
    await SpendHook().async_pre_call_hook(ctx)
    metrics = RunMetricsAccumulator(started_at=None)
    sink = PreparedUsage(record) if prepared else {}
    callback = SpendCallback(cfg, sink, metrics, ctx=None if prepared else ctx)
    physical = uuid4()
    config = {"callbacks": [callback], "run_id": physical}
    chat = model("openai", company.ledger(), spec=company.spec, route_=company.route)
    if streamed:
        assert [chunk async for chunk in chat.astream("첫 질문", config)]
    else:
        assert (await chat.ainvoke("첫 질문", config)).content == "응답"
    await SpendHook().async_post_call_hook(ctx, _hook_result_from_usage(0, sink))
    assert legacy == []
    [event] = await company.rows(SpendEvent)
    [charge] = metrics.snapshot().model_charges
    assert charge.event_id == event.event_id == uuid5(physical, "moldy/spend/0")
    assert Decimal(str(charge.cost_usd)) == event.cost_usd == COST
    assert (charge.tokens_in, charge.tokens_out) == (10, 4)
    assert await company.period() == (0, COST)


async def _incoming_team_step(company: Company, monkeypatch: pytest.MonkeyPatch) -> fence.RunFence:
    tenant = _context(company)
    monkeypatch.setattr(settings, "team_messaging_enabled", True)
    monkeypatch.setattr(settings, "team_messaging_budget", Decimal("100"))
    monkeypatch.setattr(settings, "execution_contract_mode", "enforce")
    monkeypatch.setattr(settings, "execution_contract_trials", {tenant.tenant_id: [tenant.org_id]})
    monkeypatch.setattr(fence, "async_session", company.app)
    async with company.owner() as db:
        await db.execute(
            update(Model)
            .where(Model.id == company.route.model_id)
            .values(model_name=company.route.model_name)
        )
        await db.commit()
    root, child = await _start(company.app, tenant, company.conversation, 1)
    async with tenant_session(tenant, maker=company.app) as db:
        for index in range(2):
            await send(db, child, str(index), "share", f"도착한 자료 {index}", to=root.task_id)
        await db.commit()
    return root.fence


async def test_worker_loss_debits_only_the_matching_team_delivery(
    company: Company, monkeypatch: pytest.MonkeyPatch
) -> None:
    from datetime import UTC, datetime, timedelta

    from app.llm_gateway.ledger import LONGEST_CALL
    from app.team.live import claim_next
    from app.team.model_budget import team_input

    token = await _incoming_team_step(company, monkeypatch)
    spec = replace(company.spec, run_id=token.run_id)
    ledger = company.ledger()
    with fence.run_fence_scope(token):
        items = await claim_next(token)
        assert items
        with team_input(token, frozenset(items)):
            stale = replace(company.route, output_price=PRICE_OUT * 2)
            with pytest.raises(BudgetExceeded):
                await ledger.open(RouteCall(LogicalCall(), spec, stale, 100, 100, sends=1))
            call = RouteCall(LogicalCall(), spec, company.route, 100, 100, sends=1)
            ticket = await ledger.open(call)
    [hold] = await company.rows(Reservation)
    assert call.spec.team_reservation_id == hold.reservation_id
    assert await company.period() == (hold.max_amount, 0)
    later = datetime.now(UTC) + LONGEST_CALL + timedelta(minutes=1)
    await ledger.reap(now=later)
    await ledger.reap(now=later)
    await ledger.close(call, ticket, Outcome("success", Usage(10, 4)))
    [event] = await company.rows(SpendEvent)
    assert event.cost_source == "estimate"
    assert event.cost_usd == 100 * PRICE_IN
    assert await company.period() == (hold.max_amount - event.cost_usd, event.cost_usd)


async def test_team_step_consumes_its_original_reservation_and_settles_once(
    company: Company, monkeypatch: pytest.MonkeyPatch
) -> None:
    token = await _incoming_team_step(company, monkeypatch)
    tenant = token.tenant
    spec = replace(company.spec, run_id=token.run_id)
    Provider("자료 확인").install(monkeypatch)
    chat = model("openai", company.ledger(), spec=spec, route_=company.route)
    agent = create_agent(chat, middleware=[TeamModelMiddleware()], checkpointer=InMemorySaver())
    metrics = RunMetricsAccumulator(started_at=None)
    cb = SpendCallback(_cfg(company), {}, metrics)
    config = run_configurable(str(token.conversation_id), token.run_id, tenant.tenant_id)
    with fence.run_fence_scope(token):
        await agent.ainvoke(
            {"messages": [HumanMessage("새 자료를 확인해 주세요.")]},
            {"configurable": config, "callbacks": [cb]},
            durability="sync",
        )
    [event] = await company.rows(SpendEvent)
    [hold] = await company.rows(Reservation)
    assert await company.period() == (hold.max_amount - COST, COST)
    async with tenant_session(tenant, maker=company.app) as db:
        receipt = (await db.scalars(select(Delivery))).one()
        assert receipt.reservation_id == hold.reservation_id
        assert receipt.state == "consumed"
        assert set(await db.scalars(select(Message.model_event_id))) == {event.event_id}
        run = await db.get_one(ConversationRun, token.run_id)
        snapshot = metrics.finalize("completed")
        await persist_run_metrics_and_usage(
            db, run=run, snapshot=snapshot, model_name=company.route.model_name
        )
        await db.commit()
    [booked] = await company.rows(SpendEvent)
    async with company.owner() as db:
        usage = await db.get_one(TokenUsage, booked.usage_id)
        assert (usage.run_id, usage.agent_id, usage.caller_user_id) == (
            token.run_id,
            company.spec.agent_id,
            tenant.user_id,
        )
        assert usage.model_name == company.route.model_name
    [settled] = await company.rows(Reservation)
    assert (settled.actual_amount, settled.state) == (COST, "settled")
    assert await company.period() == (0, COST)
    async with company.owner() as db:
        assert set(
            await db.scalars(
                select(Allocation.drawn).where(Allocation.reservation_id == hold.reservation_id)
            )
        ) == {COST}


async def test_delete_while_the_gateway_is_settling_does_not_return_conflict(
    company: Company, monkeypatch: pytest.MonkeyPatch
) -> None:
    tenant = _context(company)
    ledger = company.ledger()
    entered, finish = asyncio.Event(), asyncio.Event()
    settle = ledger._settle

    async def blocked(*args: Any, **kwargs: Any) -> Decimal:
        entered.set()
        await finish.wait()
        amount = await settle(*args, **kwargs)
        assert amount is not None and amount == COST
        return amount

    monkeypatch.setattr(ledger, "_settle", blocked)
    call = RouteCall(LogicalCall(), company.spec, company.route, 100, 100, sends=1)
    ticket = await ledger.open(call)
    result = asyncio.create_task(ledger.close(call, ticket, Outcome("success", Usage(10, 4))))
    try:
        await asyncio.wait_for(entered.wait(), 30)
        async with tenant_session(tenant, maker=company.app) as db:
            await delete_conversation(
                company.conversation,
                Request({"type": "http", "headers": [], "method": "DELETE", "path": "/"}),
                db=db,
                user=CurrentUser(tenant.user_id, "person@example.test", "개인"),
                context=tenant,
            )
    finally:
        finish.set()
        await result
    async with company.owner() as db:
        assert await db.get(Conversation, company.conversation) is None
    assert await company.period() == (0, COST)


async def test_chat_cap_applies_before_a_provider_send_and_observe_can_be_restored(
    company: Company, monkeypatch: pytest.MonkeyPatch
) -> None:
    wire = Provider("응답").install(monkeypatch)
    await company.limit("0.00000001")
    chat = model("openai", company.ledger(), spec=company.spec, route_=company.route)
    with pytest.raises(BudgetExceeded):
        await chat.ainvoke("요청")
    assert not wire.sent and not await company.rows(Reservation)
    observe = model(
        "openai", company.ledger(limits="observe"), spec=company.spec, route_=company.route
    )
    await observe.ainvoke("요청")
    assert await company.period() == (0, COST)
    with pytest.raises(BudgetExceeded):
        await chat.ainvoke("요청")
    assert await company.period() == (0, COST)


def _leased(company: Company) -> OwnedModel:
    from app.agent_runtime.lease_bound_model import LeaseSendGuard
    from app.agent_runtime.lease_model_factory import LeaseModelSpec, PreparedModel
    from app.agent_runtime.prepared_run_inputs import default_model_factory
    from app.agent_runtime.prepared_run_participants import _gateway_guard
    from app.llm_gateway.attempts import Limits
    from tests.authz import prepared_run_testkit as kit
    from tests.authz.lease_provider_wire import Wire

    call, route = company.spec, company.route
    assert call.org_id and call.agent_id and call.user_id and call.run_id
    binding = replace(
        kit.binding(call.run_id),
        tenant_id=call.tenant_id,
        org_id=call.org_id,
        user_id=call.user_id,
        agent_id=call.agent_id,
        conversation_id=company.conversation,
        thread_id=str(company.conversation),
    )
    spec = LeaseModelSpec(
        route.provider,
        route.model_name,
        route.api_key,
        route.base_url,
        gateway=PreparedModel(route, "chat", Limits(), {}, None),
    )
    guard = LeaseSendGuard(
        kit.lease(binding, "test-token"),
        "root",
        frozenset({"root"}),
        company.app,
        permit_opener=Wire(),
    )
    return default_model_factory(spec, _gateway_guard(spec, guard))


@pytest.mark.parametrize(
    "purpose",
    [
        "chat",
        "chat_lease",
        "chat_refusal_retry",
        "middleware",
        "trigger",
        "api",
        "builder",
        "skill_builder",
        "assistant",
        "skill_eval",
        "workflow_edit",
    ],
)
async def test_chat_and_system_callers_use_the_default_enforcing_ledger_once(
    company: Company, monkeypatch: pytest.MonkeyPatch, purpose: str
) -> None:
    from contextlib import AsyncExitStack, aclosing

    from app import database
    from app.agent_runtime.runtime.gateway_chat import chat_guard, chat_model
    from app.llm_gateway.attempts import Limits
    from app.llm_gateway.credentials import auxiliary_chat
    from app.llm_gateway.lifetime import model_lifetime
    from app.llm_gateway.system_chat import role_model

    assert settings.llm_gateway_reserve == "enforce"
    monkeypatch.setattr(database, "async_session", company.app)
    wire = Provider("답변").install(monkeypatch)
    spec = replace(company.spec, purpose="chat" if purpose == "chat_lease" else purpose)
    metrics = RunMetricsAccumulator(started_at=None)
    callback = SpendCallback(_cfg(company), {}, metrics)
    async with AsyncExitStack() as stack:
        if purpose in {"builder", "skill_builder", "assistant", "skill_eval"}:
            await stack.enter_async_context(model_lifetime())
            chat = role_model(spec, company.route)
        elif purpose == "chat_lease":
            monkeypatch.setattr(database, "async_session", lambda: pytest.fail("unbound ledger"))
            owned = await stack.enter_async_context(aclosing(_leased(company)))
            chat = owned.model
        elif purpose == "workflow_edit":
            chat = await stack.enter_async_context(
                auxiliary_chat(spec, company.route, enabled=True)
            )
        else:
            guard = chat_guard(spec, company.route, limits=Limits())
            owned = await stack.enter_async_context(aclosing(chat_model(guard)))
            chat = owned.model
        await company.limit("0.00000001")
        with pytest.raises(BudgetExceeded):
            await chat.ainvoke("첫 질문", {"callbacks": [callback]})
        assert not wire.sent
        await company.limit("10")
        result = await chat.ainvoke("둘째 질문", {"callbacks": [callback]})
        assert result.content == "답변"
    [event] = await company.rows(SpendEvent)
    [charge] = metrics.snapshot().model_charges
    assert charge.gateway_booked
    assert event.event_id == charge.event_id
    assert event.purpose == spec.purpose
    assert (event.user_id, event.agent_id) == (spec.user_id, spec.agent_id)
    assert await company.period() == (0, COST)
