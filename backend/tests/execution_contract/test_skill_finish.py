from dataclasses import replace
from datetime import UTC, datetime
from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest
from sqlalchemy import select

from app.agent_runtime.ag_ui_v1_outcomes import PUBLIC_RUN_ERROR_CODES
from app.agent_runtime.run_error_codes import protected_stream_error, run_error_code
from app.authz.execution_access import Pins
from app.chat_recovery.receipts import ToolRecoveryBlocked
from app.config import settings
from app.models.execution_contract import ChargeLink
from app.services.execution_contract.identity import ContractError
from app.skills.execution import skill_images as images
from tests.execution_contract.test_skill_images import Fixture
from tests.execution_contract.test_skill_plans import enabled_chat


@pytest.mark.parametrize(
    ("reason", "expected"),
    [
        ("access_revoked", "skill_access_revoked"),
        ("budget_exceeded", "skill_budget_exceeded"),
        ("expired", "skill_quote_expired"),
        ("provider_unknown", "skill_provider_unknown"),
        ("save_pending", "skill_save_pending"),
        ("scope_changed", "skill_plan_changed"),
        ("/private/path", "skill_plan_changed"),
    ],
)
def test_skill_failure_protected(reason, expected):
    from app.skills.execution.skill_errors import public_code

    failure = ToolRecoveryBlocked(public_code(reason))
    assert run_error_code(protected_stream_error(failure), "default") == expected
    assert expected in PUBLIC_RUN_ERROR_CODES


async def test_owner_choice_and_off_lookup(db, monkeypatch):
    from app.chat_recovery.fence import fence_for_run
    from app.routers.approvals import ImageChoice, accept_images, prepared_images
    from app.services.skill_receipts import lookup_unknown

    run, actor, _ = await enabled_chat(db)
    run.metadata_json = {"skill_policy_mode": "enforce"}
    run.run_source = "CHAT"
    fence = fence_for_run(run)
    s = Fixture()
    s.engine = "sha256:" + "b" * 64
    monkeypatch.setattr(images, "provider_for", AsyncMock(return_value=s))
    monkeypatch.setattr(settings, "skill_image_providers", [s.name])
    monkeypatch.setattr(settings, "skill_policy_mode", "enforce")
    monkeypatch.setattr(settings, "skill_image_consent", True)
    price = images.Price(s, {"model": s.model, "prompt": "same"}, {}, "same")
    batch = await images.create_batch(db, fence, actor, [price, price], s.until)
    await db.commit()
    scope = fence.tenant
    for other in [
        replace(scope, user_id=uuid4()),
        replace(scope, org_id=uuid4()),
        replace(scope, tenant_id=uuid4()),
    ]:
        assert await prepared_images(run.id, db=db, context=other) is None
    info = await prepared_images(run.id, db=db, context=scope)
    assert info and info["cost"]["max_total"] == "0.08000000"
    assert info["cost"]["items"][0]["summary"] == "same"
    from app.exceptions import ConflictError

    await db.commit()
    bad = ImageChoice(batch_id=batch.batch_id, digest="0" * 64)
    with pytest.raises(ConflictError):
        await accept_images(run.id, bad, db=db, context=scope)
    assert batch.state == "prepared"
    await db.commit()
    choice = ImageChoice(batch_id=batch.batch_id, digest=info["digest"])
    from app.models.conversation import ROOM_SOURCE, Conversation

    conversation = await db.get_one(Conversation, run.conversation_id)
    origin = conversation.source
    conversation.source = ROOM_SOURCE
    await db.commit()
    assert await prepared_images(run.id, db=db, context=scope) is None
    with pytest.raises(ConflictError):
        await accept_images(run.id, choice, db=db, context=scope)
    assert batch.state == "prepared" and batch.consent is None
    conversation.source = origin
    await db.commit()
    with pytest.raises(ConflictError):
        await accept_images(run.id, choice, db=db, context=replace(scope, user_id=uuid4()))
    assert batch.state == "prepared"
    await db.commit()
    s.account = "another"
    with pytest.raises(ConflictError):
        await accept_images(run.id, choice, db=db, context=scope)
    assert batch.state == "prepared"
    assert await prepared_images(run.id, db=db, context=scope) is None
    s.account = "demo"
    await db.commit()
    await accept_images(run.id, choice, db=db, context=scope)
    with pytest.raises(ConflictError):
        await accept_images(run.id, choice, db=db, context=scope)
    await db.commit()
    quote, _, ask = await images.bind_item(db, fence, actor, price, s.until, False)
    assert not ask
    plan = SimpleNamespace(plan_id=None, plan={"quote": quote}, call_id="1")
    item, claim = await images.reserve_and_claim(db, fence, actor, plan, price, Pins(scope))
    link = await db.get_one(images.SkillCost, item)
    link.transport_started = True
    await images.settle(db, item, claim.attempt_id, None)
    await images.cancel_unused(db, batch)
    await db.commit()
    monkeypatch.setattr(settings, "skill_image_consent", False)
    monkeypatch.setattr(settings, "skill_internal_auto", False)
    monkeypatch.setattr(settings, "skill_policy_mode", "legacy")
    with pytest.raises(ContractError):
        await lookup_unknown(db, scope.tenant_id, uuid4(), item)
    assert not s.lookups
    assert not await lookup_unknown(db, scope.tenant_id, scope.org_id, item)
    assert claim.provider_ref
    for ref, day in (("  ", datetime.now(UTC).date()), ("proof", datetime.now(UTC))):
        s.receipts[claim.provider_ref] = images.Receipt(ref, Decimal(".034"), day, b"")
        assert not await lookup_unknown(db, scope.tenant_id, scope.org_id, item)
        assert not (await db.scalars(select(ChargeLink.amount))).all()
    s.receipts[claim.provider_ref] = images.Receipt(
        "proof", Decimal(".034"), datetime.now(UTC).date(), b""
    )
    assert await lookup_unknown(db, scope.tenant_id, scope.org_id, item)
    assert await lookup_unknown(db, scope.tenant_id, scope.org_id, item)
    assert s.lookups == [claim.provider_ref] * 4
    assert (await db.scalars(select(ChargeLink.amount))).all() == [Decimal(".034")]
