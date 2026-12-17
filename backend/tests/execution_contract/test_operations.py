from datetime import UTC, datetime, timedelta
from decimal import Decimal
from uuid import uuid4

import pytest
from sqlalchemy import select

from app.authz.execution_access import Pins
from app.config import settings
from app.models.execution_contract import Attempt, ChargeLink, ExecutionRequest
from app.services import conversation_run_queue_service as queue
from app.services.conversation_run_state import transition_run
from app.services.execution_contract.budget import Quote, reserve
from app.services.execution_contract.effects import claim_effect, plan_effect
from app.services.execution_contract.identity import ContractError, Scope
from app.services.execution_contract.operations import inventory, retire_references
from app.services.execution_contract.settlement import Evidence, Line, reconcile
from tests.execution_contract.test_budget import intent
from tests.execution_contract.test_chat import CTX, submit
from tests.execution_contract.test_effects import owned
from tests.integration._seed import seed_conversation_with_agent


async def test_g11_expire_without_claim(db):
    cid = await seed_conversation_with_agent()
    item = await submit(db, cid, files=[uuid4()])
    req = await db.get(ExecutionRequest, item.execution_request_id)
    req.deadline = datetime.now(UTC) - timedelta(seconds=1)
    await db.commit()
    scope = Scope(CTX.tenant_id, CTX.org_id)
    assert (await inventory(db, scope))["files"] == 1
    assert not await queue.claim_next_input(db, conversation_id=cid, context=CTX)
    await db.commit()
    assert item.status == "canceled" and req.state == "expired" and not req.root_run_id


async def test_g11_retention_requires_settlement(db, monkeypatch):
    run, actor, token = await owned(db)
    scope = Scope(actor.tenant_id, actor.org_id)
    fee = await plan_effect(db, actor, intent())
    unused = await plan_effect(db, actor, intent("unused"))
    quote = Quote(Decimal(30), "v1", "test")
    hold = await reserve(db, fee, quote)
    other = await reserve(db, unused, quote)
    await db.commit()
    claimed = await claim_effect(db, fee.effect_id, token, fee.plan_digest, pins=Pins(token.tenant))
    await db.commit()
    monkeypatch.setattr(settings, "execution_contract_stopped", True)
    await transition_run(db, run, "failed")
    await db.commit()
    assert other.state == "released" and hold.state == "unknown"
    assert (await inventory(db, scope))["effect.unknown"] == 1
    past = datetime.now(UTC) - timedelta(minutes=1)
    row = await db.get(ExecutionRequest, actor.request_id)
    row.deadline = past
    await db.commit()
    with pytest.raises(ContractError, match="unconfirmed"):
        await retire_references(db, scope, actor.request_id, retain_until=past)
    line = Line(uuid4(), Decimal(25), datetime.now(UTC).date())
    await reconcile(db, claimed.attempt_id, Evidence("charged", "ref"), (line,))
    await db.commit()
    await retire_references(db, scope, actor.request_id, retain_until=past)
    await db.commit()
    assert actor.retired_run_id == run.id and not actor.run_id
    assert (await db.get(Attempt, claimed.attempt_id)).run_id is None
    original = (await db.scalars(select(ChargeLink))).one()
    assert original.amount == 25 and not row.root_run_id
    correction = Line(uuid4(), Decimal(10), line.occurred_on, correction_of=original.charge_id)
    result = await reconcile(
        db, claimed.attempt_id, Evidence("charged", "proof", uuid4(), "refund"), (correction,)
    )
    assert result.actual == 15


@pytest.mark.parametrize("mode", ["off", "observe"])
async def test_g11_disabled_cannot_create_holds(db, monkeypatch, mode):
    _, actor, _ = await owned(db)
    row = await plan_effect(db, actor, intent())
    monkeypatch.setattr(settings, "execution_contract_mode", mode)
    with pytest.raises(ContractError, match="unsupported"):
        await reserve(db, row, Quote(Decimal(10), "v1", "test"))
    with pytest.raises(ContractError, match="unsupported"):
        await plan_effect(db, actor, intent("second"))


async def test_g06_manual_resolution_requires_evidence(db):
    from app.services.execution_contract.effects import Intent, mark_uncertain

    run, actor, token = await owned(db)
    action = await plan_effect(
        db, actor, Intent("destroy", "one", "destructive", "a" * 64, "b" * 64, "none")
    )
    await db.commit()
    with pytest.raises(ContractError, match="approval_required"):
        await claim_effect(db, action.effect_id, token, action.plan_digest, pins=Pins(token.tenant))
    await db.commit()
    pins = Pins(
        token.tenant,
        plan_digest=action.plan_digest,
        approved_digest=action.plan_digest,
        approval_until=datetime.now(UTC) + timedelta(hours=1),
    )
    claim = await claim_effect(db, action.effect_id, token, action.plan_digest, pins=pins)
    await db.commit()
    await mark_uncertain(db, run.id, token.generation)
    await db.commit()
    with pytest.raises(ContractError, match="missing_evidence"):
        await reconcile(db, claim.attempt_id, Evidence("unsent", "no-operator"))
    verdict = Evidence("unsent", "provider-proof", uuid4(), "no delivery")
    for _ in range(2):
        assert (await reconcile(db, claim.attempt_id, verdict)).effect_state == "canceled"


async def test_g08_overage_blocks_same_provider(db):
    _, actor, token = await owned(db)
    effect = await plan_effect(db, actor, intent())
    quote = Quote(Decimal(10), "price", "example", "company")
    await reserve(db, effect, quote)
    await db.commit()
    claimed = await claim_effect(
        db, effect.effect_id, token, effect.plan_digest, pins=Pins(token.tenant)
    )
    await db.commit()
    charge = Line(uuid4(), Decimal(14), datetime.now(UTC).date())
    actual = await reconcile(db, claimed.attempt_id, Evidence("charged", "evidence"), (charge,))
    assert actual.actual == 14
    await db.commit()
    another = await plan_effect(db, actor, intent("next"))
    with pytest.raises(ContractError, match="provider_stopped"):
        await reserve(db, another, quote)
