"""The record of model calls on PostgreSQL, under the row security of the app's own login."""

from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass, replace
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from time import perf_counter
from typing import Any
from uuid import UUID, uuid4

import httpx
import pytest
from sqlalchemy import func, select, text, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from app.authz.org_context import OrgContext
from app.config import settings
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
from app.models.conversation import Conversation
from app.models.execution_contract import (
    Allocation,
    Attempt,
    BudgetPeriod,
    CompanyCharge,
    Effect,
    ExecutionRequest,
    Participant,
    Reservation,
)
from app.models.model import Model
from app.models.spend_event import SpendEvent
from app.services.execution_contract import budget, periods
from app.services.execution_contract.effects import Intent, plan_effect
from app.services.execution_contract.identity import Scope
from app.services.execution_contract.operations import detach_conversation
from app.services.execution_contract.settlement import Evidence, Line, reconcile
from app.tenancy.company_charges import accounting
from tests.authz.i06_rls_lab import RlsLab, async_url, rls_lab
from tests.integration.test_execution_contract import seed_chat
from tests.llm_gateway.fakes import Hang, Provider, frame, model, no_wait

PRICE_IN, PRICE_OUT = Decimal("0.000001"), Decimal("0.000004")


@dataclass(frozen=True)
class Company:
    owner: async_sessionmaker[AsyncSession]
    app: async_sessionmaker[AsyncSession]
    spec: CallSpec
    route: Route
    conversation: UUID

    @property
    def scope(self) -> Scope:
        return Scope(self.spec.tenant_id, self.spec.org_id)

    def ledger(self, **options: Any) -> PostgresLedger:
        return PostgresLedger(self.app, **options)

    async def limit(self, amount: str | None) -> None:
        async with self.owner() as db:
            await db.execute(
                text("UPDATE tenants SET limits = cast(:limits as json) WHERE id = :id"),
                {
                    "id": self.spec.tenant_id,
                    "limits": "{}" if amount is None else f'{{"monthly_spend_limit": "{amount}"}}',
                },
            )
            await db.commit()

    async def rows(self, table: Any) -> list[Any]:
        async with self.owner() as db:
            query = select(table).where(table.tenant_id == self.spec.tenant_id)
            return list(await db.scalars(query.order_by(table.created_at)))

    async def period(self, axis: str = "tenant") -> tuple[Decimal, Decimal]:
        async with self.owner() as db:
            row = await db.execute(
                select(BudgetPeriod.held, BudgetPeriod.posted).where(
                    BudgetPeriod.tenant_id == self.spec.tenant_id, BudgetPeriod.axis == axis
                )
            )
            held, posted = row.one()
            return held, posted


@pytest.fixture(scope="module")
def lab():
    with rls_lab() as ready:
        yield ready


@pytest.fixture
async def company(lab: RlsLab, monkeypatch: pytest.MonkeyPatch) -> AsyncIterator[Company]:
    monkeypatch.setattr(settings, "db_rls_enabled", True)
    owner = create_async_engine(async_url(lab.admin_url))
    app = create_async_engine(async_url(lab.app_url), pool_size=20, max_overflow=40)
    ctx = OrgContext(tenant_id=uuid4(), org_id=uuid4(), user_id=uuid4())
    try:
        async with AsyncSession(owner) as db:
            conversation, agent = await seed_chat(db, ctx)
            model_id = await db.scalar(select(Agent.model_id).where(Agent.id == agent))
            await db.execute(
                update(Model)
                .where(Model.id == model_id)
                .values(
                    cost_per_input_token=PRICE_IN,
                    cost_per_output_token=PRICE_OUT,
                    context_window=1000,
                    max_output_tokens=1000,
                )
            )
            await db.commit()
        spec = CallSpec("chat", ctx.tenant_id, ctx.org_id, ctx.user_id, agent, uuid4())
        route = Route(
            "openai",
            "gpt-4o-mini",
            "key-openai",
            "https://openai.example.test/v1",
            model_id,
            PRICE_IN,
            PRICE_OUT,
            max_output_tokens=1000,
        )
        yield Company(
            async_sessionmaker(owner, expire_on_commit=False),
            async_sessionmaker(app, expire_on_commit=False),
            spec,
            route,
            conversation,
        )
    finally:
        await app.dispose()
        await owner.dispose()


def asked(company: Company, ledger: PostgresLedger | None = None, **guard: Any) -> Any:
    ready = ledger or company.ledger()
    return model("openai", ready, spec=company.spec, route_=company.route, **guard)


async def test_unavailable_credential_only_charges_the_successful_fallback(
    company: Company, monkeypatch: pytest.MonkeyPatch
) -> None:
    from langchain.agents import create_agent
    from langchain_core.messages import HumanMessage
    from langgraph.checkpoint.memory import InMemorySaver

    from app.llm_authz.contract import REASON, VERDICT, Refusal
    from app.llm_gateway.middleware import RouteFallbackMiddleware
    from tests.llm_gateway.fakes import route

    headers = {VERDICT: "denied", REASON: Refusal.CREDENTIAL.value}
    wire = Provider(403, "대체 모델 응답", headers=headers).install(monkeypatch)
    alternative = route(
        "anthropic", input_price=PRICE_IN, output_price=PRICE_OUT, max_output_tokens=1000
    )
    async with company.owner() as db:
        db.add(
            Model(
                id=alternative.model_id,
                tenant_id=company.spec.tenant_id,
                provider=alternative.provider,
                model_name=alternative.model_name,
                display_name="예비 모델",
                cost_per_input_token=PRICE_IN,
                cost_per_output_token=PRICE_OUT,
                context_window=1000,
                max_output_tokens=1000,
            )
        )
        await db.commit()
    other = model("anthropic", company.ledger(), spec=company.spec, route_=alternative)
    middleware: list[Any] = [RouteFallbackMiddleware([other])]
    agent = create_agent(asked(company), middleware=middleware, checkpointer=InMemorySaver())
    result = await agent.ainvoke(
        {"messages": [HumanMessage(content="재고를 알려주세요")]},
        config={"configurable": {"thread_id": "unavailable-credential"}},
        durability="sync",
    )
    assert result["messages"][-1].text == "대체 모델 응답"
    assert wire.hosts == ["openai.example.test", "anthropic.example.test"]
    refused, success = await company.rows(Attempt)
    assert (refused.outcome, refused.error_kind, refused.http_status) == ("failed", "auth", 403)
    assert not refused.lost_amount and success.outcome == "success"
    first, second = await company.rows(Reservation)
    assert first.state == "released" and not first.actual_amount
    [expense] = await company.rows(SpendEvent)
    assert success.tokens_in and success.tokens_out
    cost = success.tokens_in * PRICE_IN + success.tokens_out * PRICE_OUT
    assert (second.state, second.actual_amount, expense.cost_usd) == ("settled", cost, cost)
    assert await company.period() == (0, cost)


async def test_an_answer_leaves_one_charge_and_no_hold(
    company: Company, monkeypatch: pytest.MonkeyPatch
) -> None:
    Provider(503, 503, "재고는 37개").install(monkeypatch)

    await asked(company).ainvoke("창고 재고 알려줘")

    cost = 10 * PRICE_IN + 4 * PRICE_OUT
    attempts = await company.rows(Attempt)
    assert [(a.attempt_no, a.outcome, a.error_kind, a.http_status) for a in attempts] == [
        (1, "failed", "server", 503),
        (2, "failed", "server", 503),
        (3, "success", None, None),
    ]
    assert (attempts[-1].tokens_in, attempts[-1].tokens_out) == (10, 4)
    assert attempts[-1].cost_source == "catalog" and attempts[-1].lost_amount is None
    [hold], [spend] = await company.rows(Reservation), await company.rows(SpendEvent)
    assert (hold.state, hold.actual_amount, hold.quote_kind) == ("settled", cost, "estimate")
    assert (spend.cost_usd, spend.purpose, spend.user_id) == (cost, "chat", company.spec.user_id)
    assert await company.period() == (0, cost)
    [request], [effect] = await company.rows(ExecutionRequest), await company.rows(Effect)
    assert (request.state, request.conversation_id, effect.state) == (
        "succeeded",
        None,
        "completed",
    )


@pytest.mark.parametrize("stream", [False, True])
async def test_a_provider_refusal_releases_the_reservation_even_with_usage(
    company: Company, monkeypatch: pytest.MonkeyPatch, stream: bool
) -> None:
    from tests.llm_gateway.fakes import ANSWERS

    original = ANSWERS["openai"]

    def filtered(text: str) -> dict[str, Any]:
        body = original(text)
        body["choices"][0]["finish_reason"] = "content_filter"
        return body

    monkeypatch.setitem(ANSWERS, "openai", filtered)
    end = frame()
    end["choices"][0]["finish_reason"] = "content_filter"
    usage = frame() | {"choices": [], "usage": original("")["usage"]}
    Provider([frame("응답"), end, usage, "[DONE]"] if stream else "응답").install(monkeypatch)
    if stream:
        async for _ in asked(company).astream("재고"):
            pass
    else:
        await asked(company).ainvoke("재고")

    [attempt], [hold] = await company.rows(Attempt), await company.rows(Reservation)
    assert (attempt.outcome, attempt.error_kind, attempt.lost_amount) == ("failed", "refusal", None)
    assert hold.state == "released" and not hold.actual_amount
    assert await company.period() == (0, 0)
    assert await company.rows(SpendEvent) == []


async def test_a_provider_that_never_answered_costs_nothing(
    company: Company, monkeypatch: pytest.MonkeyPatch
) -> None:
    Provider(503).install(monkeypatch)
    with pytest.raises(Exception, match="busy"):
        await asked(company).ainvoke("hi")
    [hold] = await company.rows(Reservation)
    assert hold.state == "released"
    assert await company.period() == (0, 0)
    assert await company.rows(SpendEvent) == []


async def test_a_send_that_may_have_been_worked_on_is_billed_at_its_input(
    company: Company, monkeypatch: pytest.MonkeyPatch
) -> None:
    Provider(httpx.ReadTimeout, "늦었습니다").install(monkeypatch)
    await asked(company).ainvoke("창고 재고 알려줘")

    first, second = await company.rows(Attempt)
    assert first.error_kind == "timeout" and first.lost_amount > 0
    spent = sorted((s.cost_source, s.cost_usd) for s in await company.rows(SpendEvent))
    assert spent == [
        ("catalog", 10 * PRICE_IN + 4 * PRICE_OUT),
        ("estimate", first.lost_amount),
    ]
    assert second.outcome == "success"
    assert await company.period() == (0, sum(amount for _, amount in spent))


async def test_a_cancelled_answer_is_settled(
    company: Company, monkeypatch: pytest.MonkeyPatch
) -> None:
    wire = Provider([frame("재고는 37개입니다"), Hang]).install(monkeypatch)

    async def read() -> None:
        async for _ in asked(company).astream("창고 재고 알려줘"):
            pass

    task = asyncio.create_task(read())
    await wire.reached.wait()
    held, _ = await company.period()
    assert held > 0
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task

    [attempt], [hold] = await company.rows(Attempt), await company.rows(Reservation)
    assert (attempt.outcome, attempt.cost_source) == ("cancelled", "estimate")
    assert hold.state == "settled" and hold.actual_amount > 0
    assert await company.period() == (0, hold.actual_amount)
    [request] = await company.rows(ExecutionRequest)
    assert request.state == "canceled"


async def _settle_what_other_tests_left(ledger: PostgresLedger) -> None:
    """The reaper reads every company, so its count is exact only once the rest is settled."""
    later = datetime.now(UTC) + LONGEST_CALL + timedelta(minutes=1)
    while await ledger.reap(now=later):
        pass


@pytest.mark.parametrize(
    ("rate", "source", "amount"),
    [
        pytest.param(PRICE_IN, "estimate", 100 * PRICE_IN, id="paid"),
        pytest.param(Decimal(0), "estimate", Decimal(0), id="free"),
        pytest.param(None, "unknown", Decimal(0), id="unpriced"),
    ],
)
async def test_the_sends_of_a_dead_process_are_settled_once(
    company: Company, rate: Decimal | None, source: str, amount: Decimal
) -> None:
    ledger = company.ledger()
    await _settle_what_other_tests_left(ledger)
    call = _call(replace(company, route=replace(company.route, input_price=rate)), tokens=100)
    ticket = await ledger.open(call)
    assert await ledger.reap() == 0

    later = datetime.now(UTC) + LONGEST_CALL + timedelta(minutes=1)
    assert sorted(await asyncio.gather(ledger.reap(now=later), ledger.reap(now=later))) == [0, 1]

    [attempt], [hold] = await company.rows(Attempt), await company.rows(Reservation)
    assert (attempt.outcome, attempt.error_kind, attempt.cost_source) == (
        "unknown",
        "worker_lost",
        source,
    )
    assert (hold.state, hold.actual_amount) == ("settled", amount)
    assert await company.period() == (0, amount)
    assert await ledger.close(call, ticket, Outcome("success", Usage(100, 50))) is None
    assert await company.period() == (0, amount)
    [entry] = await company.rows(SpendEvent)
    assert (entry.event_id, entry.cost_usd, entry.cost_source) == (
        ticket.attempt_id,
        amount,
        source,
    )
    assert (entry.tokens_in, entry.tokens_out) == (100, 0)


async def test_an_estimate_that_was_too_low_does_not_stop_the_provider(company: Company) -> None:
    ledger, call = company.ledger(), _call(company, tokens=10)
    call.output_tokens = 1
    ticket = await ledger.open(call)
    await ledger.close(call, ticket, Outcome("success", Usage(500, 500)))
    [hold] = await company.rows(Reservation)
    assert hold.actual_amount > hold.max_amount

    again = _call(company, tokens=10)
    await ledger.close(again, await ledger.open(again), Outcome("success", Usage(10, 1)))
    async with _scoped(company) as db:
        effect = await _older_effect(db, company)
        await budget.reserve(db, effect, budget.Quote(Decimal("0.01"), "v1", "openai"))


async def test_a_limit_holds_under_fifty_calls_at_once(company: Company) -> None:
    one = 100 * PRICE_IN + 100 * PRICE_OUT
    await company.limit(str(one * 20))

    assert await _open_fifty_at_once(company) == 20
    assert await company.period() == (one * 20, 0)
    assert len(await company.rows(Attempt)) == 20


async def test_fifty_cents_admits_ten_concurrent_five_cent_calls(company: Company) -> None:
    route = replace(company.route, input_price=Decimal("0.0001"), output_price=Decimal("0.0004"))
    await company.limit("0.50")

    assert await _open_fifty_at_once(replace(company, route=route)) == 10
    assert await company.period() == (Decimal("0.50"), 0)
    holds = await company.rows(Reservation)
    assert len(holds) == 10
    assert {hold.max_amount for hold in holds} == {Decimal("0.05")}


async def _open_fifty_at_once(company: Company) -> int:
    ledger = company.ledger()
    waits: list[float] = []

    async def open_one() -> bool:
        started = perf_counter()
        try:
            await ledger.open(_call(company, tokens=100, output=100))
        except BudgetExceeded:
            return False
        finally:
            waits.append(perf_counter() - started)
        return True

    opened = await asyncio.gather(*(open_one() for _ in range(50)))
    waits.sort()
    print(f"\n[limit] p50={waits[25] * 1000:.0f}ms p95={waits[47] * 1000:.0f}ms")
    return sum(opened)


async def test_the_order_of_both_reservations_cannot_deadlock(company: Company) -> None:
    """A paid tool still reserves the older way, on the same rows."""
    await company.limit("100")
    async with company.owner() as db:
        await db.execute(
            update(Agent)
            .where(Agent.id == company.spec.agent_id)
            .values(monthly_spend_limit=Decimal(50))
        )
        await db.commit()
    ledger = company.ledger()

    async def older() -> None:
        async with _scoped(company) as db:
            effect = await _older_effect(db, company)
            await budget.reserve(db, effect, budget.Quote(Decimal("0.01"), "v1", "tavily"))

    async def newer() -> None:
        call = _call(company, tokens=100, output=100)
        await ledger.close(call, await ledger.open(call), Outcome("success", Usage(100, 100)))

    await asyncio.gather(*(job() for _ in range(15) for job in (older, newer)))

    cost = 15 * (100 * PRICE_IN + 100 * PRICE_OUT)
    for axis in ("tenant", "agent"):
        assert await company.period(axis) == (Decimal("0.15"), cost)
    assert await _drift(company) == 0


async def test_a_company_without_a_limit_keeps_no_totals(company: Company) -> None:
    await company.limit(None)
    await company.ledger().open(_call(company, tokens=100))
    assert await company.rows(BudgetPeriod) == []


async def test_a_limit_set_later_counts_what_was_spent(company: Company) -> None:
    await company.limit(None)
    ledger, call = company.ledger(), _call(company, tokens=1000)
    await ledger.close(call, await ledger.open(call), Outcome("success", Usage(1000, 0)))
    await company.limit(str(1000 * PRICE_IN))
    with pytest.raises(BudgetExceeded):
        await ledger.open(_call(company, tokens=1, output=0))


async def test_observing_a_limit_refuses_nothing(company: Company) -> None:
    await company.limit("0.00000001")
    await company.ledger(limits="observe").open(_call(company, tokens=100))
    held, _ = await company.period()
    assert held > Decimal("0.00000001")


async def test_a_team_reserves_once(company: Company, monkeypatch: pytest.MonkeyPatch) -> None:
    Provider("팀 답변").install(monkeypatch)
    maximum = 1000 * PRICE_IN + 1000 * PRICE_OUT
    async with _scoped(company) as db:
        effect = await _older_effect(db, company)
        hold = await budget.reserve(db, effect, budget.Quote(maximum, "v1", "openai"))
        await budget.before_send(db, effect, hold)
        attempt = Attempt(
            **company.scope.columns(),
            effect_id=effect.effect_id,
            request_id=effect.request_id,
            path_id=effect.path_id,
            participant_id=await db.scalar(
                select(Participant.participant_id).where(
                    Participant.request_id == effect.request_id
                )
            ),
            attempt_no=1,
            owner_generation=1,
        )
        db.add(attempt)
        await db.flush()
        team, delegation = hold.reservation_id, attempt.attempt_id
    assert await company.period() == (maximum, 0)

    spec = replace(company.spec, team_reservation_id=team)
    await model("openai", company.ledger(), spec=spec, route_=company.route).ainvoke("hi")

    cost = 10 * PRICE_IN + 4 * PRICE_OUT
    assert await company.period() == (maximum - cost, cost)
    assert len(await company.rows(Reservation)) == 1
    [event] = await company.rows(SpendEvent)
    async with _scoped(company) as db:
        line = Line(event.event_id, cost, event.spent_on)
        await reconcile(db, delegation, Evidence("charged", str(event.event_id)), (line,))
    assert await company.period() == (0, cost)
    [scope] = await _allocations(company)
    assert scope.drawn == cost


async def test_an_embedding_without_a_person_is_the_companys(company: Company) -> None:
    sent: list[bytes] = []

    def answer(request: httpx.Request) -> httpx.Response:
        sent.append(request.content)
        if len(sent) == 1:
            return httpx.Response(503, request=request)
        usage = {"prompt_tokens": 7, "total_tokens": 7}
        return httpx.Response(200, json={"data": [{"embedding": [0.1]}], "usage": usage})

    spec = CallSpec("memory_index", company.spec.tenant_id)
    route = replace(company.route, output_price=Decimal(0))
    guard = GatewayGuard.of(spec, route, company.ledger(), sleep=no_wait)
    async with httpx.AsyncClient(transport=httpx.MockTransport(answer)) as client:

        async def send() -> dict[str, Any]:
            reply = await client.post(
                "https://openai.example.test/v1/embeddings", json={"input": "기억"}
            )
            return reply.raise_for_status().json()

        def measure(reply: dict[str, Any]) -> Usage:
            return Usage(reply["usage"]["prompt_tokens"])

        result = await guard.send(send, measure=measure, input_tokens=5)

    assert result["data"] and len(sent) == 2
    [request], [charge] = await company.rows(ExecutionRequest), await company.rows(CompanyCharge)
    assert (request.source_kind, request.caller_user_id, request.org_id) == (
        "memory_index",
        None,
        None,
    )
    assert charge.amount_usd == 7 * PRICE_IN
    assert await company.period() == (0, 7 * PRICE_IN)
    assert await company.rows(SpendEvent) == []


async def test_only_system_work_may_lack_a_person(company: Company) -> None:
    async with company.owner() as db:
        with pytest.raises(Exception, match="caller"):
            await db.execute(
                text(
                    "UPDATE execution_requests SET caller_user_id = NULL, source_kind = 'llm_call' "
                    "WHERE tenant_id = :tenant"
                ),
                {"tenant": await _any_request(company)},
            )


async def test_a_conversation_can_be_deleted_while_a_call_is_open(company: Company) -> None:
    """An open send of the older contract blocks the deletion. A model call does not."""
    ledger, call = company.ledger(), _call(company, tokens=100)
    await ledger.open(call)
    async with _scoped(company) as db:
        chat = await db.get_one(Conversation, company.conversation)
        assert await detach_conversation(db, chat, owner_delete=True)

    [request] = await company.rows(ExecutionRequest)
    async with company.owner() as db:
        await db.execute(
            update(ExecutionRequest)
            .where(ExecutionRequest.request_id == request.request_id)
            .values(conversation_id=company.conversation, state="failed")
        )
        await db.commit()
    async with _scoped(company) as db:
        chat = await db.get_one(Conversation, company.conversation)
        assert not await detach_conversation(db, chat, owner_delete=True)


async def test_another_company_sees_nothing(company: Company) -> None:
    await company.ledger().open(_call(company, tokens=100))
    tables = (Attempt, Effect, Reservation, BudgetPeriod)
    for table in tables:
        assert await company.rows(table), table.__tablename__
    async with company.app() as db:
        await db.execute(
            text("SELECT set_config('app.tenant_id', :tenant, true)"), {"tenant": str(uuid4())}
        )
        await db.execute(text("SELECT set_config('app.execution_accounting', 'on', true)"))
        for table in tables:
            assert await db.scalar(select(func.count()).select_from(table)) == 0


def _call(company: Company, *, tokens: int, output: int = 100) -> RouteCall:
    return RouteCall(LogicalCall(), company.spec, company.route, tokens, output, sends=1)


@asynccontextmanager
async def _scoped(company: Company) -> AsyncIterator[AsyncSession]:
    async with company.app() as db:
        await db.execute(
            text(
                "SELECT set_config('app.tenant_id', :tenant, true), "
                "set_config('app.org_id', :org, true), set_config('app.user_id', :user, true)"
            ),
            {
                "tenant": str(company.spec.tenant_id),
                "org": str(company.spec.org_id),
                "user": str(company.spec.user_id),
            },
        )
        yield db
        await db.commit()


async def _older_effect(db: AsyncSession, company: Company) -> Effect:
    spec, job = company.spec, uuid4()
    request = ExecutionRequest(
        **company.scope.columns(),
        source_kind="inspection",
        source_id=str(job),
        caller_user_id=spec.user_id,
        target_id=job,
        revision=1,
        accept_key=job.hex * 2,
        input_digest="b" * 64,
        digest_key_version="v1",
        config_digest="c" * 64,
        deadline=datetime.now(UTC) + timedelta(hours=1),
        timezone="UTC",
    )
    db.add(request)
    await db.flush()
    actor = Participant(
        **company.scope.columns(),
        request_id=request.request_id,
        job_id=job,
        path_id=job,
        run_source="inspection",
        invoker_type="user",
        caller_user_id=spec.user_id,
        actor_agent_id=spec.agent_id,
        billing_scope="member",
        policy_version="v1",
    )
    db.add(actor)
    await db.flush()
    return await plan_effect(
        db, actor, Intent(str(job), "slot", "paid", "a" * 64, "d" * 64, "none")
    )


async def _allocations(company: Company) -> list[Allocation]:
    async with company.owner() as db:
        rows = await db.scalars(
            select(Allocation)
            .join(BudgetPeriod, BudgetPeriod.period_id == Allocation.period_id)
            .where(BudgetPeriod.tenant_id == company.spec.tenant_id, BudgetPeriod.axis == "tenant")
        )
        return list(rows)


async def _any_request(company: Company) -> UUID:
    await company.ledger().open(_call(company, tokens=1))
    return company.spec.tenant_id


async def _drift(company: Company) -> int:
    """Compare the running totals with the sums that they stand for."""
    left = Allocation.allocated - Allocation.released - Allocation.drawn
    async with company.owner() as db, accounting(db):
        rows = await db.execute(
            select(BudgetPeriod.held, func.coalesce(func.sum(left), 0))
            .outerjoin(Allocation, Allocation.period_id == BudgetPeriod.period_id)
            .outerjoin(Reservation, Reservation.reservation_id == Allocation.reservation_id)
            .where(
                BudgetPeriod.tenant_id == company.spec.tenant_id,
                Reservation.state.in_(periods.OPEN),
            )
            .group_by(BudgetPeriod.period_id)
        )
        return sum(held != total for held, total in rows)


async def test_search_vector_is_available_under_the_recall_deadline_before_settlement(
    company: Company,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A reader gets a vector under observe, even after exceeding a configured ceiling."""
    from app import database
    from app.llm_gateway.guard import drain_search_settlements
    from app.models.organization import Tenant
    from app.outbound.client import outbound_http_client
    from app.services import memory_embedder, memory_vectors

    assert company.spec.org_id is not None and company.spec.user_id is not None
    context = OrgContext(
        tenant_id=company.spec.tenant_id, org_id=company.spec.org_id, user_id=company.spec.user_id
    )
    await company.limit("0.00000001")
    async with company.owner() as db:
        model_row = Model(
            tenant_id=context.tenant_id,
            provider="openai",
            model_name="synthetic-embedding",
            display_name="기억",
            kind="embedding",
            embedding_dimensions=2,
            cost_per_input_token=PRICE_IN,
        )
        db.add(model_row)
        await db.flush()
        tenant = await db.get_one(Tenant, context.tenant_id)
        embedder = memory_vectors.bind_embedder(
            tenant,
            model_row,
            org_id=context.org_id,
            api_key="fixture",
            key_base_url=None,
        )
        await db.commit()
    assert embedder is not None
    monkeypatch.setattr(database, "async_session", company.app)
    monkeypatch.setattr(settings, "llm_gateway_reserve", "enforce")

    def reply(request: httpx.Request) -> httpx.Response:
        assert request.url == httpx.URL("https://api.openai.com/v1/embeddings")
        assert request.method == "POST"
        payload = json.loads(request.content)
        assert payload["model"] == "synthetic-embedding"
        assert payload["input"] == ["기억"]
        assert payload["dimensions"] == 2
        return httpx.Response(
            200, json={"data": [{"index": 0, "embedding": [3, 4]}], "usage": {"prompt_tokens": 15}}
        )

    def client(**kwargs: Any) -> httpx.AsyncClient:
        return outbound_http_client(**kwargs, transport=httpx.MockTransport(reply))

    monkeypatch.setattr("app.llm_gateway.adapters.outbound_http_client", client)
    started = perf_counter()
    [result] = await memory_embedder.search_embeddings(
        embedder, context, ["기억"], seconds=settings.memory_embedding_timeout_seconds
    )
    elapsed = perf_counter() - started
    await drain_search_settlements()
    assert result.tolist() == pytest.approx([0.6, 0.8])
    assert elapsed < settings.memory_embedding_timeout_seconds
    cost = PRICE_IN * 15
    [entry], [hold] = await company.rows(SpendEvent), await company.rows(Reservation)
    assert (entry.purpose, entry.user_id, entry.tokens_in, entry.cost_usd) == (
        "memory_search",
        context.user_id,
        15,
        cost,
    )
    assert (hold.state, hold.actual_amount) == ("settled", cost)
    assert await company.period() == (0, cost)


async def test_concurrent_retries_share_the_remaining_limit_and_recover_once(
    company: Company,
) -> None:
    await company.limit("0.11")
    ledger = company.ledger()
    route = replace(company.route, input_price=Decimal("0.01"), output_price=Decimal("0.01"))
    calls = [_call(replace(company, route=route), tokens=3, output=2) for _ in range(2)]
    first = await asyncio.gather(*(ledger.open(call) for call in calls))
    timeout = Failure(LLMErrorKind.TIMEOUT, "maybe", 504)
    for call, ticket in zip(calls, first, strict=True):
        await ledger.close(call, ticket, Outcome("failed", failure=timeout, final=False))
        call.sends += 1

    async def retry(call: RouteCall) -> bool:
        try:
            await ledger.open(call)
        except BudgetExceeded:
            await ledger.abandon(call, Failure(LLMErrorKind.BUDGET))
            return False
        return True

    admitted = await asyncio.gather(*(retry(call) for call in calls))
    assert sum(admitted) == 1
    assert await company.period() == (Decimal("0.05"), Decimal("0.06"))
    assert await _drift(company) == 0
    later = datetime.now(UTC) + LONGEST_CALL + timedelta(minutes=1)
    await asyncio.gather(ledger.reap(now=later), ledger.reap(now=later))
    assert await company.period() == (0, Decimal("0.09"))
    events = await company.rows(SpendEvent)
    assert sum(event.cost_usd for event in events) == Decimal("0.09")
    assert all(
        (event.tokens_in, event.tokens_out, event.cost_source) == (3, 0, "estimate")
        for event in events
    )


async def test_reaper_skips_a_retry_while_its_response_is_being_recorded(company: Company) -> None:
    ledger = company.ledger()
    await _settle_what_other_tests_left(ledger)
    call = _call(company, tokens=0, output=100)
    first = await ledger.open(call)
    failure = Failure(LLMErrorKind.SERVER, status=503)
    await ledger.close(call, first, Outcome("failed", failure=failure, final=False))
    call.sends += 1
    retry = await ledger.open(call)
    later = datetime.now(UTC) + LONGEST_CALL + timedelta(minutes=1)
    async with company.owner() as writer:
        await writer.get_one(Attempt, retry.attempt_id, with_for_update=True)
        assert await ledger.reap(now=later) == 0
        assert await company.period() == (100 * PRICE_OUT, 0)
    await ledger.close(call, retry, Outcome("success", Usage(0, 5)))
    assert await company.period() == (0, 5 * PRICE_OUT)
