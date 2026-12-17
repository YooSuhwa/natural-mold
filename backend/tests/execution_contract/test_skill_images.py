import asyncio
import os
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace
from uuid import UUID, uuid4

import pytest
from sqlalchemy import func, select

from app.agent_runtime import skill_images as images
from app.authz.execution_access import Pins
from app.models.execution_contract import ChargeLink, Reservation
from app.models.organization import Tenant
from app.models.skill_execution import ImageItem
from app.services.execution_contract.identity import ContractError
from tests.execution_contract.test_effects import owned


class Fixture:
    engine = os.getenv("TEST_STUDIO_IMAGE", "")
    maximum = Decimal(".04")
    name = "fixture"
    rate = "1"
    account = "demo"
    model = "gpt-image-2"
    base_url = "https://fixture.invalid/v1"

    def __init__(self):
        self.binding: tuple[UUID, str] = (uuid4(), "1")
        self.receipts: dict[str, images.Receipt] = {}
        self.lookups: list[str] = []
        self.until = datetime.now(UTC) + timedelta(minutes=15)

    async def send(self, key, request, files) -> images.Receipt:
        raise AssertionError("unexpected payment")

    async def lookup(self, key) -> images.Receipt | None:
        self.lookups.append(key)
        return self.receipts.get(key)

    def accepts(self, request):
        return True


async def test_capture_original_script():
    if not Fixture.engine:
        pytest.skip("TEST_STUDIO_IMAGE required")
    key = "scripts/generate_image.py"
    tree = {
        key: await asyncio.to_thread(
            Path("app/seed/system_skill_packages/image-generation/" + key).read_bytes
        )
    }
    req = await images.capture(
        Fixture(),
        tree,
        {"prompt": "주차 안내 표지", "model": None, "image_size": "1K", "aspect_ratio": "16:9"},
        {},
    )
    assert req["url"] == "https://fixture.invalid/v1/images/generations"
    assert req["payload"] == {
        "model": "gpt-image-2",
        "prompt": "주차 안내 표지",
        "size": "1536x864",
    }


@pytest.mark.parametrize(
    "path", ["both", "cancel", "lost", "insufficient", "changed", "excess", "replacement"]
)
async def test_two_pictures(db, path):
    run, actor, fence = await owned(db)
    s = Fixture()

    def price(label):
        return images.Price(s, {"model": s.model, "prompt": label}, {}, label)

    batch = await images.create_batch(db, fence, actor, [price("one"), price("two")], s.until)
    tenant = await db.get_one(Tenant, actor.tenant_id)
    tenant.limits = {"monthly_spend_limit": "0.07" if path == "insufficient" else "0.08"}
    await db.commit()
    decisions = []
    for n in range(2):
        q = price(["one", "other" if path == "changed" else "two"][n])
        quote, expiry, ask = await images.bind_item(db, fence, actor, q, s.until, False)
        decisions.append(ask)
        if n and path == "changed":
            assert ask
            assert (
                await db.scalars(select(Reservation.state).where(Reservation.state == "released"))
            ).all() == ["released"]
            return
        item = await db.get_one(ImageItem, images.UUID(quote["item_id"]))
        if not n:
            assert ask and quote["max_total"] == "0.08000000"
            assert len((await images.preview(db, quote, expiry))["items"]) == 2
        plan = SimpleNamespace(
            plan_id=None,
            plan={"quote": quote},
            request_id=actor.request_id,
            path_id=actor.path_id,
            plan_digest="a" * 64,
            call_id=str(n),
            state="approved",
        )
        if ask:
            await images.consent(db, plan)
        await db.commit()
        if path == "insufficient":
            with pytest.raises(ContractError):
                await images.reserve_and_claim(db, fence, actor, plan, q, Pins(fence.tenant))
            await db.rollback()
            assert not await db.scalar(select(Reservation))
            return
        item_id, claim = await images.reserve_and_claim(
            db, fence, actor, plan, q, Pins(fence.tenant)
        )
        await db.commit()
        assert item_id == item.item_id and claim.send and claim.provider_ref
        assert await db.scalar(select(func.sum(Reservation.max_amount))) == Decimal(".08")
        if path == "lost":
            result = await images.settle(db, item_id, claim.attempt_id, None)
            assert result.accounting_state == "unknown"
            await db.commit()
        with pytest.raises(ContractError):
            await images.reserve_and_claim(db, fence, actor, plan, q, Pins(fence.tenant))
        receipt = images.Receipt("invoice" + str(n), Decimal(".034"), datetime.now(UTC).date(), b"")

        if path == "excess":
            from dataclasses import replace

            await images.settle(
                db, item_id, claim.attempt_id, replace(receipt, amount=Decimal(".045"))
            )
            await db.commit()
            assert await db.scalar(select(func.sum(ChargeLink.amount))) == Decimal(".045")
            await images.cancel_unused(db, batch)
            with pytest.raises(ContractError, match="provider_suspended"):
                await images.create_batch(db, fence, actor, [price("again")], s.until)
            return
        if path == "replacement":
            from dataclasses import replace

            await images.settle(db, item_id, claim.attempt_id, replace(receipt, data=b"first"))
            await db.commit()
            with pytest.raises(ContractError):
                await images.settle(db, item_id, claim.attempt_id, replace(receipt, data=b"second"))
            return
        s.receipts[claim.provider_ref] = receipt
        for _ in range(2):
            await images.recover_receipt(db, item_id, claim.attempt_id, s)
            await db.commit()
        assert s.lookups[-2:] == [claim.provider_ref, claim.provider_ref]
        if path == "cancel":
            await images.cancel_unused(db, batch)
            await db.commit()
            assert await db.scalar(select(func.sum(ChargeLink.amount))) == Decimal(".034")
            assert await db.scalar(select(Reservation.state).where(Reservation.state == "released"))
            return
    assert decisions == [True, False]
    assert await db.scalar(select(func.sum(ChargeLink.amount))) == Decimal(".068")


@pytest.mark.parametrize(
    "change",
    ["new_account", "new_connection", "new_inspection", "new_price", "expired", "forged", "off"],
)
async def test_limited_preapproval_and_transfer_binding(db, change, monkeypatch):
    from dataclasses import replace

    from app.config import settings
    from app.models.execution_contract import Effect

    run, actor, fence = await owned(db)
    fence = replace(fence, skill_policy_mode="enforce")
    monkeypatch.setattr(settings, "skill_policy_mode", "enforce")
    monkeypatch.setattr(settings, "skill_image_consent", True)
    service = Fixture()
    q = images.Price(service, {"model": service.model, "prompt": "same"}, {}, "same", "b" * 64)
    batch = await images.create_batch(db, fence, actor, [q, q], service.until)
    await db.flush()
    group = await images.items(db, batch)
    bound = images.consent_digest(batch, group)
    await db.commit()
    if change in ("forged", "off"):
        if change == "off":
            monkeypatch.setattr(settings, "skill_image_consent", False)
        else:
            bound = "c" * 64
        with pytest.raises(ContractError):
            await images.preauthorize(db, fence, batch.batch_id, run.user_id, bound)
        assert batch.state == "prepared"
    else:
        await images.preauthorize(db, fence, batch.batch_id, run.user_id, bound)
        await db.commit()
        if change == "expired":
            batch.expires_at = datetime.now(UTC) - timedelta(seconds=1)
            await db.flush()
        elif change == "new_account":
            service.account = "different"
        elif change == "new_connection":
            service.binding = (service.binding[0], "next")
        elif change == "new_inspection":
            q = replace(q, inspection_digest="d" * 64)
        else:
            service.maximum = Decimal("0.05")
        quote, _, ask = await images.bind_item(db, fence, actor, q, service.until, False)
        assert ask and quote["batch_id"] != str(batch.batch_id)
        assert batch.state == "canceled" and all(i.state == "canceled" for i in group)
        with pytest.raises(ContractError):
            await images.preview(db, {**quote, "max_total": "0.00000001"}, service.until)
    assert not await db.scalar(select(Reservation))
    assert not await db.scalar(select(Effect))


def test_batch_rejects_top_level_price_and_wrong_length():
    from pydantic import BaseModel, ValidationError

    schema = images.batch_tool(None).get_input_schema()
    assert issubclass(schema, BaseModel)
    picture = {
        "prompt": "거리",
        "model": "gpt-image-2",
        "aspect_ratio": "16:9",
        "image_size": "1K",
        "references": [],
    }
    schema.model_validate({"items": [picture, picture]})
    for raw in (
        {"items": [picture, picture], "price": 0},
        {"items": [picture]},
        {"items": [picture, picture, picture]},
    ):
        with pytest.raises(ValidationError):
            schema.model_validate(raw)


def test_missing_price_stays_required_on_all_approval_surfaces():
    from app.agent_runtime.ag_ui_v1_interrupt_payload import _approvals
    from app.approvals.service import _view

    value = {
        "action_requests": [
            {"name": "execute_in_skill", "args": {"command": "private"}, "cost_required": True}
        ],
        "review_configs": [
            {"action_name": "execute_in_skill", "allowed_decisions": ["approve", "reject"]}
        ],
    }
    for item in (
        _view(value, ())[0],
        (_approvals(value) or {})["metadata"]["moldy"]["action_requests"][0],
    ):
        assert item["cost_required"] and item["args"] == {} and not item.get("cost_preview")
