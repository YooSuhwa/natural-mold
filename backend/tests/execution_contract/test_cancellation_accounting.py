from datetime import UTC, datetime
from decimal import Decimal
from uuid import uuid4

import pytest
from sqlalchemy import select

from app.authz.execution_access import Pins
from app.hooks.base import ModelCharge
from app.models.daily_spend_user import DailySpendUser
from app.models.execution_contract import Allocation, ChargeLink, ExecutionRequest
from app.models.organization import Tenant
from app.services.conversation_run_state import request_cancel_run, transition_run
from app.services.execution_contract.budget import Quote, reserve
from app.services.execution_contract.effects import claim_effect, plan_effect
from app.services.execution_contract.identity import ContractError
from app.services.execution_contract.settlement import Evidence, Line, reconcile
from app.tenancy.limit_usage import period_of, spend_used
from tests.execution_contract.test_budget import intent
from tests.execution_contract.test_effects import owned
from tests.test_spend_recovery import writer


@pytest.mark.parametrize("billing", ["company", "member"])
@pytest.mark.parametrize("result", ["unstarted", "unsent", "charged"])
async def test_stop_releases_only_unused_amount_and_late_receipt_posts_once(db, billing, result):
    run, actor, fence = await owned(db)
    tenant = await db.get_one(Tenant, actor.tenant_id)
    tenant.limits = {"monthly_spend_limit": 1}
    effect = await plan_effect(db, actor, intent())
    hold = await reserve(db, effect, Quote(Decimal("1.00"), "test-rate", "synthetic", billing))
    await db.commit()

    async def allocations():
        rows = (
            await db.scalars(
                select(Allocation)
                .where(Allocation.reservation_id == hold.reservation_id)
                .execution_options(populate_existing=True)
            )
        ).all()
        assert len(rows) == (1 if billing == "company" else 5)
        return {(a.allocated, a.released) for a in rows}

    assert await allocations() == {(1, 0)}
    assert hold.state == "reserved"
    claim = None
    if result != "unstarted":
        claim = await claim_effect(
            db, effect.effect_id, fence, effect.plan_digest, pins=Pins(fence.tenant), paid=True
        )
        assert claim.send
        await db.commit()
    await request_cancel_run(db, run)
    await db.commit()
    assert run.cancel_requested_at and await allocations() == {(1, 0)}
    await transition_run(db, run, "canceled", cancellation_ack_worker_id=run.worker_instance_id)
    await db.commit()
    req = await db.get_one(ExecutionRequest, actor.request_id)
    assert req.state == "canceled" and run.status == "canceled"
    if claim is not None:
        assert hold.state == "unknown" and await allocations() == {(1, 0)}
        assert not await db.scalar(select(ChargeLink))
        await reconcile(db, claim.attempt_id, Evidence("unknown", ""))
        assert await allocations() == {(1, 0)}
        day = datetime.now(UTC).date()
        key = uuid4()
        line = (
            Line(key, Decimal("0.25"), day)
            if billing == "company"
            else Line.measured(ModelCharge(key, 30, 14, 0.25, None, day))
        )
        proof = (
            Evidence("unsent", "canceled-before-send", uuid4(), "verified")
            if result == "unsent"
            else Evidence("charged", "synthetic-receipt")
        )
        for _ in range(2):
            await reconcile(db, claim.attempt_id, proof, (line,) if result == "charged" else ())
            await db.commit()
            await writer().recover()
        if result == "charged":
            with pytest.raises(ContractError, match="conflicting_event"):
                await reconcile(db, claim.attempt_id, proof, (Line(key, Decimal("0.75"), day),))
    charged = result == "charged"
    assert await allocations() == {(1, Decimal("0.75") if charged else 1)}
    assert len((await db.scalars(select(ChargeLink))).all()) == int(charged)
    assert hold.state == ("settled" if charged else "released")
    assert await spend_used(db, "tenant", tenant.id, period_of(tenant.settings)) == (
        Decimal("0.25") if charged else 0
    )
    daily = await db.scalar(select(DailySpendUser))
    if charged and billing == "member":
        assert daily and daily.request_count == 1 and daily.total_cost_usd == Decimal("0.25")
    else:
        assert daily is None
    await db.refresh(req)
    assert req.state == "canceled" and run.status == "canceled"
