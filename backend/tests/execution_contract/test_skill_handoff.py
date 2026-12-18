from datetime import UTC, datetime
from unittest.mock import AsyncMock

import pytest
from sqlalchemy import select

from app.chat_recovery.fence import claim_run_owner, fence_for_run
from app.chat_recovery.receipts import ToolDispatch, blocking_receipt_code
from app.config import settings
from app.models.execution_contract import Attempt, ChargeLink
from app.services.execution_contract.effects import mark_uncertain
from app.services.execution_contract.identity import digest
from app.skills.execution import execution_plans as plans
from app.skills.execution import skill_dispatch
from app.skills.execution import skill_images as images
from tests.execution_contract.test_skill_images import Fixture
from tests.execution_contract.test_skill_sequence import verified_chat


async def test_takeover_of_interrupted_image_requires_proof_before_any_transport(db, monkeypatch):
    run, actor, _ = await verified_chat(db)
    await verify_takeover(db, monkeypatch, run, actor)


async def verify_takeover(db, monkeypatch, run, actor, *, other_receipt=None):
    run.metadata_json = {"skill_policy_mode": "enforce"}
    run.run_source = "CHAT"
    await db.commit()
    fence = fence_for_run(run)
    service = Fixture()
    service.engine = "sha256:" + "b" * 64
    monkeypatch.setattr(images, "provider_for", AsyncMock(return_value=service))
    monkeypatch.setattr(settings, "skill_image_providers", [service.name])
    monkeypatch.setattr(settings, "skill_policy_mode", "enforce")
    monkeypatch.setattr(settings, "skill_image_consent", True)
    price = images.Price(service, {"model": service.model, "prompt": "one"}, {}, "one")
    batch = await images.create_batch(db, fence, actor, [price, price], service.until)
    await db.commit()
    group = await images.items(db, batch)
    await images.preauthorize(
        db, fence, batch.batch_id, run.user_id, images.consent_digest(batch, group)
    )
    await db.commit()
    args = {"command": "image", "skill_directory": "image-generation"}
    call = ToolDispatch("photo", "execute_in_skill", digest(args), False)
    target = plans.Target(
        {"profile": None, "connection": []}, True, image=price, expires=service.until
    )

    async def resolve(*_, action, plan):
        assert action == "send" and plan.plan_digest == digest(plan.plan)
        return target

    monkeypatch.setattr(plans, "resolve", resolve)
    actor, req, epoch = await plans.authorize(db, fence, "prepare")
    plan = await plans.prepare(
        db,
        fence,
        actor,
        req,
        epoch,
        "turn:0:0",
        {"id": call.call_id, "name": call.tool_name, "args": args},
        target,
        [],
        company=await plans.policy_key(db, actor.tenant_id),
    )
    assert plan.decision == "AUTO"
    lookup = [str(plan.plan_id), plan.plan_digest]
    await db.commit()
    job = await skill_dispatch.claim(db, fence, call, args, None, lookup)
    assert job.payment is not None
    item_id, original = job.payment
    assert original.send and original.provider_ref
    hold = (await db.get_one(images.SkillCost, item_id)).reservation_id
    from app.services.skill_handoff import pending_images

    assert set(await pending_images(db, run)) == {call.call_id}
    link = await db.get_one(images.SkillCost, item_id)
    link.transport_started = True
    await db.flush()
    assert not await pending_images(db, run)
    link.transport_started = False
    await db.flush()
    monkeypatch.setattr(settings, "skill_image_consent", False)
    assert not await pending_images(db, run)
    monkeypatch.setattr(settings, "skill_image_consent", True)
    assert await blocking_receipt_code(db, run.id) == "recovery_effect_unconfirmed"
    assert (
        await blocking_receipt_code(db, run.id, recovery_run=run, pending_call_ids={call.call_id})
        is None
    )
    assert (
        await blocking_receipt_code(db, run.id, recovery_run=run, pending_call_ids={"other"})
        == "recovery_effect_unconfirmed"
    )
    assert (
        await blocking_receipt_code(
            db,
            run.id,
            recovery_run=run,
            pending_call_ids={call.call_id},
            completed_call_ids={call.call_id},
        )
        == "recovery_effect_unconfirmed"
    )
    from app.services.skill_handoff import transfer_images

    savepoint = await db.begin_nested()
    await transfer_images(db, run)
    assert not await pending_images(db, run)
    await savepoint.rollback()
    assert set(await pending_images(db, run)) == {call.call_id}
    await transfer_images(db, run)
    await mark_uncertain(db, run.id, fence.generation)
    current = claim_run_owner(run, "replacement")
    await db.commit()
    old = await db.get_one(Attempt, original.attempt_id)
    assert old.ended_at and old.outcome == "canceled"
    with pytest.raises(plans.ContractError):
        await images.begin_transport(db, fence, job)
    with pytest.raises(plans.ContractError):
        await images.settle(db, item_id, original.attempt_id, None)
    assert (
        await blocking_receipt_code(db, run.id, recovery_run=run, pending_call_ids={call.call_id})
        is None
    )
    await db.commit()
    restarted = await skill_dispatch.claim(db, current, call, args, None, lookup)
    assert restarted.payment is not None
    item, claim = restarted.payment
    assert item == item_id and claim.send and claim.attempt_id != original.attempt_id
    assert claim.provider_ref and claim.provider_ref == original.provider_ref
    assert (await db.get_one(images.SkillCost, item_id)).reservation_id == hold
    await db.commit()
    await skill_dispatch.recheck_locked(db, current, restarted)
    assert await images.begin_transport(db, current, restarted)
    await db.commit()
    assert not await images.begin_transport(db, current, restarted)
    assert (
        await blocking_receipt_code(db, run.id, recovery_run=run, pending_call_ids={call.call_id})
        == "recovery_effect_unconfirmed"
    )
    await transfer_images(db, run)
    await mark_uncertain(db, run.id, current.generation)
    await db.commit()
    assert (await db.get_one(Attempt, claim.attempt_id)).outcome == "unknown"
    from app.services.skill_receipts import lookup_unknown

    assert actor.org_id
    if other_receipt:
        service.receipts[claim.provider_ref] = images.Receipt(
            other_receipt, service.maximum, datetime.now(UTC).date(), b""
        )
        assert not await lookup_unknown(db, actor.tenant_id, actor.org_id, item_id)
        assert not (await db.scalars(select(ChargeLink.amount))).all()
        assert (await db.get_one(images.SkillCost, item_id)).receipt is None
    service.receipts[claim.provider_ref] = images.Receipt(
        claim.provider_ref, service.maximum, datetime.now(UTC).date(), b""
    )
    assert await lookup_unknown(db, actor.tenant_id, actor.org_id, item_id)
    assert (await db.scalars(select(ChargeLink.amount))).all() == [service.maximum]
    return claim.provider_ref
