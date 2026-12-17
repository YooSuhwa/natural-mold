from datetime import UTC, datetime, timedelta
from decimal import Decimal
from uuid import uuid4

import pytest
from sqlalchemy import func, select

from app.authz.execution_access import Pins
from app.hooks.base import ModelCharge
from app.models.daily_spend_user import DailySpendUser
from app.models.execution_contract import Allocation, BudgetPeriod, ChargeLink, Reservation
from app.models.organization import Tenant
from app.services.execution_contract.budget import (
    Lifetime,
    Quote,
    before_send,
    reserve,
    reserve_bundle,
)
from app.services.execution_contract.effects import Intent, claim_effect, plan_effect
from app.services.execution_contract.identity import ContractError
from app.services.execution_contract.settlement import Evidence, Line, reconcile
from app.services.spend_flush import write_daily_spend
from app.services.spend_writer import SpendEntry
from app.services.tenant_usage import tenant_usage
from app.tenancy.limit_usage import period_of, spend_used
from tests.execution_contract.test_effects import owned


def intent(key="one"):
    return Intent(key, key, "paid", "a" * 64, "b" * 64, "key")


@pytest.mark.parametrize("company", [False, True])
async def test_g08_lost_then_confirmed_and_replayed(db, company):
    run, actor, fence = await owned(db)
    row = await plan_effect(db, actor, intent())
    tenant = await db.get(Tenant, actor.tenant_id)
    tenant.limits = {"monthly_spend_limit": 100}
    hold = await reserve(
        db, row, Quote(Decimal(70), "price", "stub", "company" if company else "member")
    )
    await db.commit()
    claim = await claim_effect(
        db, row.effect_id, fence, row.plan_digest, pins=Pins(fence.tenant), paid=True
    )
    await db.commit()
    assert claim.send
    assert hold.max_amount == 70
    unknown = await reconcile(db, claim.attempt_id, Evidence("unknown", ""))
    await db.commit()
    assert unknown.accounting_state == "unknown"
    assert (await db.scalars(select(Allocation.released))).all() == [0] * (1 if company else 5)
    day = datetime.now(UTC).date()
    event = uuid4()
    line = (
        Line(event, Decimal(25), day)
        if company
        else Line.measured(ModelCharge(event, 10, 20, 25, None, day))
    )
    for _ in range(2):
        posted = await reconcile(db, claim.attempt_id, Evidence("charged", "provider"), (line,))
        await db.commit()
        assert posted.actual == 25
    if not company:
        await write_daily_spend(
            db,
            [
                SpendEntry(
                    day,
                    actor.caller_user_id,
                    10,
                    20,
                    Decimal(25),
                    actor.actor_agent_id,
                    org_id=actor.org_id,
                    tenant_id=actor.tenant_id,
                    event_id=event,
                )
            ],
        )
    assert await db.scalar(select(func.count()).select_from(ChargeLink)) == 1
    assert (await db.scalars(select(Allocation.released))).all() == [45] * (1 if company else 5)
    assert await spend_used(db, "tenant", tenant.id, period_of(tenant.settings)) == 25
    summary = await tenant_usage(db, tenant.id, day, day)
    assert summary.total_cost_usd == 25
    assert (await db.scalar(select(func.sum(DailySpendUser.total_cost_usd))) or 0) == (
        0 if company else 25
    )
    charge = await db.scalar(select(ChargeLink))
    refund = Line(uuid4(), Decimal(5), day, correction_of=charge.charge_id)
    evidence = Evidence("charged", "correction", uuid4(), "refund")
    for _ in range(2):
        assert (await reconcile(db, claim.attempt_id, evidence, (refund,))).actual == 20
    assert await spend_used(db, "tenant", tenant.id, period_of(tenant.settings)) == 20
    with pytest.raises(ContractError, match="excess_refund"):
        await reconcile(
            db,
            claim.attempt_id,
            evidence,
            (Line(uuid4(), Decimal(21), day, correction_of=charge.charge_id),),
        )


async def test_g07_period_change_rechecks_cap_and_atomic_bundle(db):
    _, actor, _ = await owned(db)
    tenant = await db.get(Tenant, actor.tenant_id)
    tenant.limits = {"monthly_spend_limit": 100}
    one = await plan_effect(db, actor, intent())
    two = await plan_effect(db, actor, intent("two"))
    q = Quote(Decimal(70), "price", "stub")
    with pytest.raises(ContractError, match="budget_exceeded"):
        await reserve_bundle(db, [(one, q, ()), (two, q, ())])
    assert await db.scalar(select(func.count()).select_from(Reservation)) == 0
    now = datetime.now(UTC)
    lifetime = Lifetime("bundle", uuid4(), now - timedelta(days=60), Decimal(80))
    hold = await reserve(db, one, q, (lifetime,), now=now - timedelta(days=40))
    tenant.limits = {"monthly_spend_limit": 50}
    await db.commit()
    with pytest.raises(ContractError, match="budget_exceeded"):
        await before_send(db, one, hold, now=now)
    assert await db.scalar(select(func.sum(Allocation.released))) == 0
    tenant.limits = {"monthly_spend_limit": 100}
    await db.commit()
    await before_send(db, one, hold, now=now)
    assert await db.scalar(select(func.sum(Allocation.released))) == 350
    assert (
        await db.scalar(
            select(func.count())
            .select_from(BudgetPeriod)
            .where(BudgetPeriod.period_kind == "lifetime")
        )
        == 1
    )


async def test_approval_must_match_paid_plan(db):
    _, actor, fence = await owned(db)
    row = await plan_effect(db, actor, intent())
    hold = await reserve(db, row, Quote(Decimal(70), "price", "test"))
    await db.commit()
    pins = Pins(fence.tenant, plan_digest="c" * 64, approved_digest="c" * 64)
    with pytest.raises(ContractError, match="stale"):
        await claim_effect(db, row.effect_id, fence, row.plan_digest, pins=pins)
    assert hold.state == "reserved"


@pytest.mark.parametrize("outcome", ["charged", "unknown", "unsent"])
async def test_conflicting_proof_keeps_reservation(db, outcome):
    _, actor, fence = await owned(db)
    row = await plan_effect(db, actor, intent())
    hold = await reserve(db, row, Quote(Decimal(70), "price", "test"))
    await db.commit()
    claim = await claim_effect(db, row.effect_id, fence, row.plan_digest, pins=Pins(fence.tenant))
    await db.commit()
    lines = (Line(uuid4(), Decimal(1), datetime.now(UTC).date()),)
    if outcome == "unsent":
        await reconcile(db, claim.attempt_id, Evidence("completed", "yes", uuid4(), "confirmed"))
        await db.commit()
        lines = ()
    with pytest.raises(ContractError, match="missing_evidence|conflicting_event"):
        await reconcile(
            db,
            claim.attempt_id,
            Evidence(outcome, "no" if not lines else "", uuid4(), "reason"),
            lines,
        )
    await db.refresh(hold)
    assert hold.state == "dispatching"


async def test_moved_bundle_posts_only_to_the_new_scope(db):
    _, actor, token = await owned(db)
    now = datetime.now(UTC)
    previous = Lifetime("bundle", uuid4(), now, Decimal(70))
    current = Lifetime("bundle", uuid4(), now, Decimal(70))
    quote = Quote(Decimal(70), "version", "test", quote_id=uuid4())
    first = await plan_effect(db, actor, intent())
    await reserve(db, first, quote, (previous,))
    renewed = Quote(Decimal(70), "version", "test", quote_id=uuid4())
    await reserve(db, first, renewed, (current,), renew=True)
    await db.commit()
    confirmed = await claim_effect(
        db, first.effect_id, token, first.plan_digest, pins=Pins(token.tenant)
    )
    await db.commit()
    await reconcile(
        db,
        confirmed.attempt_id,
        Evidence("charged", "ref"),
        (Line(uuid4(), Decimal(25), now.date()),),
    )
    await db.commit()
    second = await plan_effect(db, actor, intent("second"))
    assert (await reserve(db, second, quote, (previous,))).state == "reserved"
    third = await plan_effect(db, actor, intent("third"))
    with pytest.raises(ContractError, match="budget_exceeded"):
        await reserve(db, third, quote, (current,))
