from dataclasses import replace
from decimal import Decimal
from uuid import uuid4, uuid5

import pytest
from sqlalchemy import select
from sqlalchemy.orm.attributes import flag_modified

from app.hooks.base import ModelCharge
from app.models.daily_spend_user import DailySpendUser
from app.models.execution_contract import Attempt, BudgetPeriod, ChargeLink, Reservation
from app.models.skill_evaluation import SkillEvaluationRun
from app.models.spend_event import SpendEvent
from app.services.execution_contract.evaluation import finish_evaluation
from app.services.execution_contract.identity import ContractError, digest
from app.services.execution_contract.settlement import Evidence, Line, reconcile
from app.skills.intake.agent_budget import usage_for_run
from tests.execution_contract.test_agent_budget import FIRST, GRADE, SECOND
from tests.execution_contract.test_agent_budget import scenario as scenario
from tests.execution_contract.test_evaluation import job as job

pytest_plugins = ["tests.authz.test_f13_skill_evaluation"]


def charge(scenario, attempt_id, *, incoming=10, outgoing=2, total=None, source=None):
    amount = (
        Decimal(total)
        if total is not None
        else (Decimal("0.000003") * incoming + Decimal("0.000015") * outgoing)
    )
    model = ModelCharge(
        uuid5(attempt_id, "model"), incoming, outgoing, float(amount), None, scenario.start.date()
    )
    return replace(Line.measured(model), amount=amount, source=source)


async def hold_for(db, scenario, slot):
    return (
        await db.scalars(
            select(Reservation)
            .where(Reservation.quote_id == uuid5(scenario.context.run_id, slot))
            .execution_options(populate_existing=True)
        )
    ).one()


async def spend(db):
    return (
        await db.scalars(select(DailySpendUser).execution_options(populate_existing=True))
    ).one()


@pytest.mark.parametrize("status", ["completed", "cancelled", "failed"])
async def test_late_receipt_settles_only_the_original_uncertain_attempt(db, scenario, status):
    await scenario.reserve(db)
    first = await scenario.claim(db)
    await db.commit()
    line = charge(scenario, first.attempt_id)
    posted = await reconcile(db, first.attempt_id, Evidence("charged", FIRST), (line,))
    assert posted.actual == Decimal("0.00006000")
    await db.commit()
    second = await scenario.claim(db, SECOND)
    await db.commit()
    context = scenario.context
    run = await db.get_one(SkillEvaluationRun, context.run_id)
    run.status = status
    await db.flush()
    await finish_evaluation(db, context.organization, context.run_id)
    await db.commit()
    assert (await hold_for(db, scenario, FIRST)).state == "settled"
    assert (await hold_for(db, scenario, SECOND)).state == "unknown"
    assert (await hold_for(db, scenario, GRADE)).state == "released"
    events = {e["slot"]: e for e in await usage_for_run(db, context.organization, context.run_id)}
    assert set(events) == {FIRST, SECOND}
    assert events[FIRST]["cost_usd"] == "0.00006000" and events[FIRST]["tokens_in"] == 10
    assert events[SECOND]["cost_usd"] is None and events[SECOND]["tokens_in"] is None
    assert (await spend(db)).total_cost_usd == line.amount
    late = charge(scenario, second.attempt_id, incoming=25)
    for _ in range(2):
        result = await reconcile(db, second.attempt_id, Evidence("charged", SECOND), (late,))
        assert result.actual == Decimal("0.00010500")
        await db.commit()
    linked = (await db.scalars(select(ChargeLink).filter_by(attempt_id=second.attempt_id))).one()
    event = await db.get_one(SpendEvent, (context.organization.tenant_id, linked.event_id))
    assert linked.event_id == late.event_id and linked.amount == event.cost_usd == late.amount
    daily = await spend(db)
    assert daily.total_cost_usd == line.amount + late.amount
    assert daily.total_tokens_in == 35 and daily.total_tokens_out == 4
    events = {e["slot"]: e for e in await usage_for_run(db, context.organization, context.run_id)}
    assert events[SECOND]["cost_usd"] == "0.00010500"
    assert events[SECOND]["event_id"] == str(late.event_id)
    assert events[SECOND]["attempt_id"] == str(second.attempt_id)
    for other in (
        replace(context.organization, user_id=uuid4()),
        replace(context.organization, org_id=uuid4()),
        replace(context.organization, tenant_id=uuid4()),
    ):
        assert await usage_for_run(db, other, context.run_id) == []


async def test_overage_posts_in_full_and_blocks_other_providers_in_the_same_run(db, scenario):
    await scenario.reserve(db)
    grant = await scenario.claim(db)
    await db.commit()
    line = charge(scenario, grant.attempt_id, incoming=60000, outgoing=50)
    result = await reconcile(db, grant.attempt_id, Evidence("charged", FIRST), (line,))
    await db.commit()
    assert result.actual == Decimal("0.18075000") == (await spend(db)).total_cost_usd
    await db.commit()
    with pytest.raises(ContractError, match="provider_stopped"):
        await scenario.claim(db, GRADE)
    assert (await hold_for(db, scenario, GRADE)).state == "reserved"


@pytest.mark.parametrize("mutation", ["event", "tokens", "amount", "source", "duplicate"])
async def test_gateway_receipt_conflicts_preserve_original_event_and_amount(db, scenario, mutation):
    await scenario.reserve(db)
    grant = await scenario.claim(db, GRADE)
    await db.commit()
    source = digest(["https://gateway.invalid/v1", "first-call"])
    line = charge(scenario, grant.attempt_id, total="0.00420000", source=source)
    proof = Evidence("charged", source)
    result = await reconcile(db, grant.attempt_id, proof, (line,))
    await db.commit()
    assert result.actual == line.amount
    assert line.model
    if mutation == "event":
        line = replace(line, event_id=uuid4())
    elif mutation == "amount":
        line = charge(scenario, grant.attempt_id, total="0.00320000", source=source)
    elif mutation == "tokens":
        line = replace(line, model=replace(line.model, tokens_in=70))
    elif mutation == "source":
        another = digest(["https://gateway.invalid/v1", "second-call"])
        proof = Evidence("charged", another)
        line = replace(line, source=another)
    replayed = await reconcile(db, grant.attempt_id, proof, (line,))
    await db.commit()
    expected = "completed" if mutation == "duplicate" else "conflict"
    assert replayed.effect_state == expected
    assert (await db.get_one(Attempt, grant.attempt_id, populate_existing=True)).outcome == expected
    assert replayed.actual == (await spend(db)).total_cost_usd == Decimal("0.00420000")
    link = (await db.scalars(select(ChargeLink))).one()
    assert link.evidence_ref == f"{source}//" and link.event_id == uuid5(grant.attempt_id, "model")


@pytest.mark.parametrize("mutation", ["event", "amount", "unmeasured", "reference", "multiple"])
async def test_unconfirmed_receipts_never_create_a_charge(db, scenario, mutation):
    async def balances():
        periods = await db.execute(
            select(BudgetPeriod.held, BudgetPeriod.posted).where(
                BudgetPeriod.tenant_id == scenario.context.organization.tenant_id
            )
        )
        return set(periods.tuples())

    await scenario.reserve(db)
    grant = await scenario.claim(db)
    await db.commit()
    line = charge(scenario, grant.attempt_id)
    if mutation == "event":
        line = charge(scenario, uuid4())
    elif mutation == "amount":
        line = charge(scenario, grant.attempt_id, total="0.00")
    elif mutation == "unmeasured":
        line = replace(line, model=None)
    proof = Evidence("charged", SECOND if mutation == "reference" else FIRST)
    receipt = (line, line) if mutation == "multiple" else (line,)
    result = await reconcile(db, grant.attempt_id, proof, receipt)
    await db.commit()
    assert result.effect_state == "conflict" and result.accounting_state == "unknown"
    assert (await hold_for(db, scenario, FIRST)).actual_amount is None
    assert await db.scalar(select(SpendEvent)) is None
    assert await db.scalar(select(ChargeLink)) is None
    quoted = Decimal(scenario.plan["cost"])
    assert await balances() == {(quoted, 0)}

    confirmed = charge(scenario, grant.attempt_id)
    remaining = quoted - Decimal(scenario.plan["slot_routes"]["agent"]["unit_usd"])
    for _ in range(2):
        await reconcile(db, grant.attempt_id, Evidence("charged", FIRST), (confirmed,))
        await db.commit()
        assert await balances() == {(remaining, confirmed.amount)}


async def test_proven_zero_gateway_fee_is_distinct_from_unknown_or_reused_receipt(db, scenario):
    await scenario.reserve(db)
    grant = await scenario.claim(db, GRADE)
    await db.commit()
    source = digest(["https://gateway.invalid/v1", "zero-fee-call"])
    proof = Evidence("charged", source)
    line = charge(scenario, grant.attempt_id, total="0", source=source)
    result = await reconcile(db, grant.attempt_id, proof, (line,))
    assert result.actual == Decimal(0)
    await db.commit()
    slot = "grade/1/0/with_skill/1"
    next_grant = await scenario.claim(db, slot)
    await db.commit()
    reused = charge(scenario, next_grant.attempt_id, total="0", source=source)
    result = await reconcile(db, next_grant.attempt_id, proof, (reused,))
    await db.commit()
    assert result.actual is None and result.effect_state == "conflict"
    ctx = scenario.context
    usage = {
        event["slot"]: event for event in await usage_for_run(db, ctx.organization, ctx.run_id)
    }
    assert usage[GRADE]["cost_usd"] == "0.00000000" and usage[slot]["cost_usd"] is None
    assert (await spend(db)).total_tokens_in == 10


async def test_only_an_operator_with_a_reason_and_proof_may_release_an_unknown(db, scenario):
    await scenario.reserve(db)
    grant = await scenario.claim(db)
    await db.commit()
    await reconcile(db, grant.attempt_id, Evidence("unknown", FIRST))
    await db.commit()
    proof = Evidence("unsent", "case-24", uuid4(), "confirmed_no_send")
    for invalid in (
        replace(proof, operator=None),
        replace(proof, reason="  "),
        replace(proof, reference=""),
    ):
        with pytest.raises(ContractError, match="missing_evidence"):
            await reconcile(db, grant.attempt_id, invalid)
        assert (await hold_for(db, scenario, FIRST)).state == "unknown"
    await reconcile(db, grant.attempt_id, proof)
    await db.commit()
    hold = await hold_for(db, scenario, FIRST)
    assert hold.state == "released"
    assert hold.reconciliation_ref == f"case-24/{proof.operator}/confirmed_no_send"
    assert await usage_for_run(db, scenario.context.organization, scenario.context.run_id) == []
    assert await db.scalar(select(SpendEvent)) is None
    recovered = await usage_for_run(
        db, scenario.context.organization, scenario.context.run_id, include_unsent=True
    )
    (unsent,) = recovered
    assert unsent["slot"] == FIRST and unsent["attempt_id"] == str(grant.attempt_id)
    assert unsent["unsent"] is True and unsent["cost_usd"] is None
    assert unsent["tokens_in"] is None and unsent["tokens_out"] is None


@pytest.mark.parametrize(
    ("read_rate", "expected"), [("0.00000100", "0.00004400"), ("0.00000300", "0.00006000")]
)
async def test_late_cache_receipt_must_preserve_the_original_count_even_at_equal_prices(
    db, scenario, read_rate, expected
):
    run = await db.get_one(SkillEvaluationRun, scenario.context.run_id)
    scenario.plan["slot_routes"]["agent"]["cost_per_cache_read_token"] = read_rate
    run.run_config = scenario.context.config
    flag_modified(run, "run_config")
    await db.commit()
    await scenario.reserve(db)
    grant = await scenario.claim(db)
    await db.commit()
    evidence = Evidence("charged", FIRST)
    raw = charge(scenario, grant.attempt_id, total=expected)
    for bad in (raw, replace(raw, tokens_cached=11)):
        rejected = await reconcile(db, grant.attempt_id, evidence, (bad,))
        assert rejected.effect_state == "conflict"
        assert await db.scalar(select(ChargeLink)) is None
        await db.commit()
    good = replace(raw, tokens_cached=8)
    for _ in range(2):
        confirmed = await reconcile(db, grant.attempt_id, evidence, (good,))
        assert confirmed.actual == Decimal(expected)
        await db.commit()
    assert (await spend(db)).total_cost_usd == Decimal(expected)
    changed = await reconcile(db, grant.attempt_id, evidence, (replace(good, tokens_cached=7),))
    assert changed.effect_state == "conflict"
    assert (await db.get_one(Attempt, grant.attempt_id, populate_existing=True)).tokens_cached == 8
    assert (await spend(db)).total_cost_usd == Decimal(expected)
