"""A send that an evaluation paid for leaves once, and only as the person approved it."""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from contextlib import aclosing
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from decimal import Decimal
from typing import Any
from uuid import uuid4

import pytest
from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import settings
from app.llm_authz.tokens import TokenUnavailable
from app.llm_gateway import transports
from app.llm_gateway.attempts import Limits
from app.llm_gateway.contracts import CallSpec, LogicalCall, ReservedSend, Route
from app.llm_gateway.guard import LOGICAL_CALL, GatewayGuard
from app.llm_gateway.reserved import ReservedSendChanged, ReservedSendUsed
from app.models.execution_contract import Attempt, Effect, Participant, Reservation
from app.models.skill_evaluation import SkillEvaluationRun
from app.models.spend_event import SpendEvent
from app.services.execution_contract.budget import Quote
from app.services.execution_contract.evaluation import claim_evaluation
from app.services.skill_evaluation_worker_state import mark_running
from app.skills.intake.evaluation_send import CALLER, LlmGateway
from tests.authz.private_scope_fixture import PrivateScopes
from tests.authz.test_f13_skill_evaluation import _enforce
from tests.conftest import make_user
from tests.execution_contract.test_budget import intent
from tests.llm_gateway.fakes import ANSWERS, Cut, Provider

pytest_plugins = ["tests.authz.test_f13_skill_evaluation"]

SLOT = "agent/0/0/with_skill/0"
MODEL = "gpt-4o-mini"
ADDRESS = {
    "openai": "https://api.openai.com/v1",
    "openai_compatible": "https://litellm.example.test/v1",
}
SOURCES = ["answer-openai", "answer-openai_compatible", "agent-openai", "agent-openai_compatible"]
OTHER_SLOT = "grade/0/0/with_skill/0"
OTHER_QUOTE = "c" * 64


@dataclass
class Approved:
    spec: CallSpec
    route: Route
    reserved: ReservedSend
    provider: Provider

    async def send(self) -> Any:
        async def ask(guard: GatewayGuard) -> Any:
            keyed = replace(guard, route=replace(guard.route, api_key="synthetic"))
            async with aclosing(transports.chat_model(keyed)) as owned:
                return await owned.model.ainvoke("질문")

        return await LlmGateway().send(
            spec=self.spec,
            route=self.route,
            reserved=self.reserved,
            limits=Limits(1, 1),
            seconds=30,
            call=ask,
        )


@pytest.fixture(params=SOURCES)
async def approved(
    request: pytest.FixtureRequest,
    db: AsyncSession,
    queued: SkillEvaluationRun,
    private_scopes: PrivateScopes,
    monkeypatch: pytest.MonkeyPatch,
) -> Approved:
    """One claimed call of a running evaluation, as its quote describes it."""
    kind, _, provider = request.param.partition("-")
    ctx, address = private_scopes.first, ADDRESS[provider]
    quote: dict[str, Any] = {"quote_id": intent().plan}
    if kind == "agent":
        slot = {"provider": provider, "model_name": MODEL, "base_url": address}
        quote["slot_routes"] = {"agent": slot, "grade": slot}
    else:
        quote |= {"provider": provider, "model": MODEL}
        quote |= {"gateway": address} if provider == "openai_compatible" else {}
    monkeypatch.setattr(settings, "execution_contract_trials", None)
    _enforce(
        monkeypatch,
        (f"user:{queued.user_id}", "can_edit", f"skill:{queued.skill_id}"),
        (f"user:{queued.user_id}", "can_use", f"skill:{queued.skill_id}"),
    )
    await mark_running(db, queued)
    hold = Quote(Decimal(5), "v1", "test")
    claim = await claim_evaluation(db, ctx, queued.id, intent(SLOT), hold)
    queued.kind, queued.run_config = kind, {"quote": quote}
    await db.commit()
    for host in ("api", "litellm"):
        monkeypatch.setitem(ANSWERS, host, ANSWERS["openai"])
    return Approved(
        CallSpec(CALLER, ctx.tenant_id, ctx.org_id, ctx.user_id),
        Route(provider, MODEL, "", base_url=address),
        ReservedSend(queued.id, SLOT, quote["quote_id"], claim.attempt_id),
        Provider("답").install(monkeypatch),
    )


async def one(db: AsyncSession, table: type[Any]) -> Any:
    return (await db.scalars(select(table).execution_options(populate_existing=True))).one()


async def test_an_approved_send_leaves_once_and_books_nothing(
    db: AsyncSession, approved: Approved
) -> None:
    assert (await approved.send()).content == "답"
    attempt = await one(db, Attempt)
    assert (attempt.purpose, attempt.transport) == ("skill_eval_paid", "direct")
    assert attempt.route_key == replace(approved.route, api_key="synthetic").key
    assert (attempt.tokens_in, attempt.tokens_out) == (10, 4)
    assert attempt.latency_ms is not None and attempt.error_kind is None
    assert (attempt.ended_at, attempt.outcome, attempt.lost_amount) == (None, None, None)
    hold = await one(db, Reservation)
    assert (hold.state, hold.actual_amount) == ("dispatching", None)
    assert (await one(db, Effect)).state == "dispatching"
    assert not await db.scalar(select(SpendEvent))

    with pytest.raises(ReservedSendUsed):
        await approved.send()
    assert len(approved.provider.sent) == 1


type Change = Callable[[AsyncSession, Approved], Awaitable[None]]


def row(table: type[Any], **values: Any) -> Change:
    async def change(db: AsyncSession, _: Approved) -> None:
        await db.execute(update(table).values(values))

    return change


def quoted(**values: Any) -> Change:
    async def change(db: AsyncSession, _: Approved) -> None:
        run = await one(db, SkillEvaluationRun)
        run.run_config = {"quote": run.run_config["quote"] | values}

    return change


def held(**values: Any) -> Change:
    async def change(_: AsyncSession, approved: Approved) -> None:
        approved.reserved = replace(approved.reserved, **values)

    return change


def routed(**values: Any) -> Change:
    async def change(_: AsyncSession, approved: Approved) -> None:
        approved.route = replace(approved.route, **values)

    return change


async def another_sender(db: AsyncSession, approved: Approved) -> None:
    user = await make_user(db)
    approved.spec = replace(approved.spec, user_id=user.id)


async def another_run_owner(db: AsyncSession, _: Approved) -> None:
    user = await make_user(db)
    await db.execute(update(SkillEvaluationRun).values(user_id=user.id))


async def another_starter(db: AsyncSession, _: Approved) -> None:
    user = await make_user(db)
    await db.execute(update(Participant).values(caller_user_id=user.id))


def copied(source: Any, **changes: Any) -> Any:
    columns = {column.key: getattr(source, column.key) for column in source.__table__.columns}
    return type(source)(**columns | changes)


async def claimed_slot(db: AsyncSession, approved: Approved) -> None:
    """The run claimed this slot too, but that hold does not pay for this attempt."""
    effect, hold = await one(db, Effect), await one(db, Reservation)
    other = copied(effect, effect_id=uuid4(), slot_key=OTHER_SLOT)
    db.add(other)
    await db.flush()
    db.add(copied(hold, reservation_id=uuid4(), effect_id=other.effect_id))
    approved.reserved = replace(approved.reserved, slot=OTHER_SLOT)


async def another_run(db: AsyncSession, approved: Approved) -> None:
    """The same person runs the same quote twice. Each run may use only its own attempts."""
    run, actor = await one(db, SkillEvaluationRun), await one(db, Participant)
    second = copied(run, id=uuid4())
    db.add(second)
    await db.flush()
    db.add(copied(actor, participant_id=uuid4(), job_id=second.id))
    approved.reserved = replace(approved.reserved, job_id=second.id)


CHANGES = {
    "slot": held(slot=OTHER_SLOT),
    "claimed_slot": claimed_slot,
    "quote": held(quote_id=OTHER_QUOTE),
    "quote_of_the_run": quoted(quote_id=OTHER_QUOTE),
    "quote_of_the_hold": row(Effect, plan_digest=OTHER_QUOTE),
    "model": routed(model_name="gpt-4o"),
    "provider": routed(provider="anthropic", base_url="https://api.anthropic.com"),
    "run": another_run,
    "sender": another_sender,
    "run_owner": another_run_owner,
    "starter": another_starter,
    "cancelled": row(SkillEvaluationRun, cancellation_requested_at=datetime(2026, 12, 29)),
    "ended": row(SkillEvaluationRun, status="failed"),
    "retired": row(Effect, state="unknown"),
    "released": row(Reservation, state="released"),
}


@pytest.mark.parametrize("change", CHANGES.values(), ids=CHANGES)
@pytest.mark.parametrize("approved", ["answer-openai_compatible", "agent-openai"], indirect=True)
async def test_a_send_that_differs_from_its_approval_never_leaves(
    db: AsyncSession, approved: Approved, change: Change
) -> None:
    original = replace(approved)
    await change(db, approved)
    await db.commit()
    with pytest.raises(ReservedSendChanged):
        await approved.send()
    with pytest.raises(ReservedSendUsed):
        await original.send()
    assert not approved.provider.sent
    attempt = await one(db, Attempt)
    assert (attempt.transport, attempt.error_kind, attempt.ended_at) == (None, None, None)


def slot_route(**values: Any) -> dict[str, Any]:
    route = {"provider": "openai", "model_name": MODEL, "base_url": ADDRESS["openai"]}
    return {"slot_routes": {"agent": route | values}}


PROXY = "https://proxy.example.test/v1"
CLAUDE = "https://api.anthropic.com"
ROUTES: list[tuple[str, str, list[Change]]] = [
    ("another_litellm", "answer-openai_compatible", [routed(base_url=PROXY)]),
    ("another_litellm", "agent-openai_compatible", [routed(base_url=PROXY)]),
    ("unofficial", "answer-openai", [routed(base_url=PROXY)]),
    ("unnamed", "answer-openai", [routed(base_url=None)]),
    ("quoted_litellm", "answer-openai", [quoted(gateway=ADDRESS["openai_compatible"])]),
    ("another_official", "agent-openai", [routed(base_url="https://api.openai.com")]),
    ("quoted_unofficial", "agent-openai", [quoted(**slot_route(base_url=PROXY))]),
    (
        "both_unofficial",
        "agent-openai",
        [quoted(**slot_route(base_url=PROXY)), routed(base_url=PROXY)],
    ),
    ("provider", "answer-openai", [routed(provider="anthropic", base_url=CLAUDE)]),
    ("provider", "agent-openai", [routed(provider="openai_compatible")]),
    (
        "quote_of_another_kind",
        "answer-openai",
        [quoted(**slot_route(model_name="gpt-4o")), routed(model_name="gpt-4o")],
    ),
    (
        "quote_of_another_kind",
        "agent-openai",
        [quoted(provider="openai", model="gpt-4o"), routed(model_name="gpt-4o")],
    ),
]


@pytest.mark.parametrize(
    ("approved", "changes"),
    [pytest.param(source, changes, id=f"{name}-{source}") for name, source, changes in ROUTES],
    indirect=["approved"],
)
async def test_only_the_quoted_route_at_its_own_address_is_used(
    db: AsyncSession, approved: Approved, changes: list[Change]
) -> None:
    for change in changes:
        await change(db, approved)
    await db.commit()
    with pytest.raises(ReservedSendChanged):
        await approved.send()
    assert not approved.provider.sent


@pytest.mark.parametrize("approved", ["agent-openai"], indirect=True)
@pytest.mark.parametrize("owner", ["tenant_id", "org_id", "nobody"])
async def test_another_owner_cannot_touch_the_attempt(
    db: AsyncSession, approved: Approved, private_scopes: PrivateScopes, owner: str
) -> None:
    original = replace(approved)
    another = {owner: getattr(private_scopes.second, owner, None)}
    changed = {"user_id": None} if owner == "nobody" else another
    approved.spec = replace(approved.spec, **changed)
    with pytest.raises(ReservedSendUsed):
        await approved.send()
    assert not approved.provider.sent
    assert (await original.send()).content == "답"


@pytest.mark.parametrize("approved", ["agent-openai"], indirect=True)
async def test_an_attempt_that_recovery_ended_is_not_sent(
    db: AsyncSession, approved: Approved
) -> None:
    await row(Attempt, ended_at=datetime.now(UTC), outcome="unknown")(db, approved)
    await db.commit()
    with pytest.raises(ReservedSendUsed):
        await approved.send()
    assert not approved.provider.sent
    assert (await one(db, Attempt)).purpose is None


@pytest.mark.parametrize("approved", ["answer-openai_compatible", "agent-openai"], indirect=True)
@pytest.mark.parametrize(
    ("answer", "status", "kind"),
    [(429, 429, "rate_limit"), (500, 500, "server"), (Cut, None, "connect")],
)
async def test_a_failed_send_is_not_repeated(
    db: AsyncSession,
    approved: Approved,
    monkeypatch: pytest.MonkeyPatch,
    answer: Any,
    status: int | None,
    kind: str,
) -> None:
    approved.provider = Provider(answer, "답").install(monkeypatch)
    with pytest.raises(Exception) as error:  # noqa: PT011 - each SDK has its own type
        await approved.send()
    assert not isinstance(error.value, ReservedSendUsed | ReservedSendChanged)
    with pytest.raises(ReservedSendUsed):
        await approved.send()
    assert len(approved.provider.sent) == 1
    attempt = await one(db, Attempt)
    assert (attempt.http_status, attempt.ended_at, attempt.lost_amount) == (status, None, None)
    assert attempt.error_kind == kind
    assert (await one(db, Reservation)).state == "dispatching"


@pytest.mark.parametrize("approved", ["agent-openai"], indirect=True)
async def test_a_paid_send_does_not_join_the_call_around_it(approved: Approved) -> None:
    outer = LogicalCall()
    token = LOGICAL_CALL.set(outer)
    try:
        await approved.send()
        assert LOGICAL_CALL.get() is outer
    finally:
        LOGICAL_CALL.reset(token)
    assert (outer.sends, outer.stopped) == (0, False)


@pytest.mark.parametrize("approved", ["agent-openai"], indirect=True)
async def test_a_token_that_cannot_be_issued_stops_the_send_and_keeps_the_hold(
    db: AsyncSession, approved: Approved, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(settings, "llm_gateway_transport", "agentgateway")
    monkeypatch.setattr(settings, "llm_authz_token_secret", "")
    approved.route = replace(approved.route, transport="agentgateway")
    with pytest.raises(TokenUnavailable):
        await approved.send()
    assert not approved.provider.sent
    attempt = await one(db, Attempt)
    assert (attempt.purpose, attempt.transport) == ("skill_eval_paid", "agentgateway")
    assert attempt.error_kind is not None
    assert (await one(db, Reservation)).state == "dispatching"
