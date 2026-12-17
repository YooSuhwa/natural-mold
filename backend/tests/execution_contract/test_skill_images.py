import asyncio
import os
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace
from uuid import uuid4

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
        self.binding = (uuid4(), "1")
        self.until = datetime.now(UTC) + timedelta(minutes=15)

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


@pytest.mark.parametrize("path", ["both", "cancel", "lost", "insufficient", "changed"])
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

        async def lookup(key, claim=claim, receipt=receipt):
            assert key == claim.provider_ref
            return receipt

        s.lookup = lookup
        for _ in range(2):
            await images.recover_receipt(db, item_id, claim.attempt_id, s)
            await db.commit()
        if path == "cancel":
            await images.cancel_unused(db, batch)
            await db.commit()
            assert await db.scalar(select(func.sum(ChargeLink.amount))) == Decimal(".034")
            assert await db.scalar(select(Reservation.state).where(Reservation.state == "released"))
            return
    assert decisions == [True, False]
    assert await db.scalar(select(func.sum(ChargeLink.amount))) == Decimal(".068")
