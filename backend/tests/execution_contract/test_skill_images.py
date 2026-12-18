import asyncio
import json
import os
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import UUID, uuid4

import pytest
from sqlalchemy import func, select

from app.authz.execution_access import Pins
from app.models.execution_contract import ChargeLink, Reservation
from app.models.organization import Tenant
from app.models.skill_execution import ImageItem
from app.services.execution_contract.identity import ContractError
from app.skills.execution import skill_images as images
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

    def accepts(self, request, files):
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
    "path",
    ["both", "cancel", "lost", "insufficient", "changed", "excess", "replacement", "duplicate"],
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

        if path == "duplicate" and n:
            from dataclasses import replace

            duplicate = replace(receipt, ref="invoice0")
            result = await images.settle(db, item_id, claim.attempt_id, duplicate)
            assert result.accounting_state == "unknown"
            await db.commit()
            s.receipts[claim.provider_ref] = duplicate
            assert await images.recover_receipt(db, item_id, claim.attempt_id, s) is None
            assert await db.scalar(select(func.sum(ChargeLink.amount))) == Decimal(".034")
            assert (await db.get_one(images.SkillCost, item_id)).receipt is None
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
    [
        "new_account",
        "new_connection",
        "new_inspection",
        "new_price",
        "expired",
        "forged",
        "off",
        "company_off",
    ],
)
async def test_limited_preapproval_and_transfer_binding(db, change, monkeypatch):
    from dataclasses import replace

    from app.config import settings
    from app.models.execution_contract import Effect
    from tests.execution_contract.test_skill_plans import enabled_chat

    run, actor, fence = await enabled_chat(db)
    fence = replace(fence, skill_policy_mode="enforce")
    monkeypatch.setattr(settings, "skill_policy_mode", "enforce")
    monkeypatch.setattr(settings, "skill_image_consent", True)
    service = Fixture()
    service.engine = "sha256:" + "b" * 64
    monkeypatch.setattr(images, "provider_for", AsyncMock(return_value=service))
    monkeypatch.setattr(settings, "skill_image_providers", [service.name])
    q = images.Price(service, {"model": service.model, "prompt": "same"}, {}, "same", "b" * 64)
    batch = await images.create_batch(db, fence, actor, [q, q], service.until)
    await db.flush()
    group = await images.items(db, batch)
    bound = images.consent_digest(batch, group)
    await db.commit()
    if change in ("forged", "off", "company_off"):
        if change == "company_off":
            tenant = await db.get_one(Tenant, actor.tenant_id)
            tenant.settings = {"runtime_capabilities": {"skill_approvals": "legacy"}}
            await db.commit()
        elif change == "off":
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


@pytest.mark.parametrize("change", ["room", "different_run", "off"])
async def test_saved_batch_tool_checks_private_run_before_quoting(
    db, tmp_path, monkeypatch, change
):
    from dataclasses import replace
    from unittest.mock import Mock

    from app.chat_recovery.fence import run_fence_scope
    from app.config import settings
    from app.marketplace.skill_runtime import SkillToolContext

    run, _, fence = await owned(db)
    ctx = SkillToolContext(
        str(run.conversation_id),
        tmp_path,
        tmp_path,
        user_id=run.user_id,
        agent_id=run.agent_id,
        tenant_id=fence.tenant.tenant_id,
        goal_sandbox_run_id=str(run.id),
    )
    tool = images.batch_tool(ctx)
    monkeypatch.setattr(settings, "skill_policy_mode", "enforce")
    monkeypatch.setattr(settings, "skill_image_consent", change != "off")
    if change == "room":
        ctx.requires_sandbox = True
    if change == "different_run":
        ctx.goal_sandbox_run_id = str(uuid4())
    session = Mock(side_effect=AssertionError("unexpected image preparation"))
    monkeypatch.setattr(images, "open_run_session", session)
    picture = {
        "prompt": "거리",
        "model": "gpt-image-2",
        "aspect_ratio": "16:9",
        "image_size": "1K",
        "references": [],
    }
    with run_fence_scope(replace(fence, skill_policy_mode="enforce")), pytest.raises(ContractError):
        await tool.ainvoke({"items": [picture, picture]})
    session.assert_not_called()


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


async def test_capture_edit_preserves_korean_fields_and_order():
    import hashlib

    if not Fixture.engine:
        pytest.skip("TEST_STUDIO_IMAGE required")
    script = "scripts/generate_image.py"
    tree = {
        script: await asyncio.to_thread(
            Path("app/seed/system_skill_packages/image-generation/" + script).read_bytes
        )
    }
    prompt = "자전거와 하늘만 수정해 주세요"
    params = {"prompt": prompt, "model": None, "image_size": "1K", "aspect_ratio": "16:9"}
    raw = {"b.png": b"\x89PNG\r\n\x1a\nfirst", "a.jpg": b"\xff\xd8\xffsecond"}
    service = Fixture()
    req = await images.capture(service, tree, params, raw)
    assert req["url"] == service.base_url + "/images/edits"
    assert req["payload"] == [
        ["model", None, "text/plain", service.model],
        ["prompt", None, "text/plain", prompt],
        ["size", None, "text/plain", "1536x864"],
        ["image[]", "source-0.png", "image/png", hashlib.sha256(raw["b.png"]).hexdigest()],
        ["image[]", "source-1.jpg", "image/jpeg", hashlib.sha256(raw["a.jpg"]).hexdigest()],
    ]
    service.base_url = "https://openrouter.ai/api/v1"
    service.model = ""
    with pytest.raises(ContractError):
        await images.capture(service, tree, params, raw)
    generated = await images.capture(service, tree, params, {})
    assert generated["url"] == service.base_url + "/chat/completions"
    assert generated["model"] == "openai/gpt-5.4-image-2"


@pytest.mark.parametrize(
    "base",
    [
        "https://openrouter.ai.example.net/v1",
        "https://example.net/openrouter.ai",
        "https://openrouter.ai/api/other",
    ],
)
async def test_openrouter_requires_exact_registered_origin_and_path(monkeypatch, base):
    from app.config import settings

    service = Fixture()
    service.base_url = base
    service.engine = "sha256:" + "a" * 64
    monkeypatch.setattr(settings, "skill_image_consent", True)
    monkeypatch.setattr(settings, "skill_image_providers", [service.name])
    monkeypatch.setattr(images, "provider_for", AsyncMock(return_value=service))
    with pytest.raises(ContractError):
        await images.provider(None, None)


async def test_edit_locks_sources_and_keeps_the_original_order(monkeypatch):
    import hashlib

    from app.config import settings
    from app.services.document_studio import sources

    service = Fixture()
    service.engine = "sha256:" + "f" * 64
    monkeypatch.setattr(settings, "skill_image_consent", True)
    monkeypatch.setattr(settings, "skill_image_providers", [service.name])
    monkeypatch.setattr(images, "provider_for", AsyncMock(return_value=service))
    prompt = "순서대로 편집"
    names = ["나.png", "가.png"]
    data = {n: n.encode() for n in reversed(names)}
    refs = {
        n: SimpleNamespace(
            artifact=uuid4(), version=uuid4(), sha256=hashlib.sha256(data[n]).hexdigest()
        )
        for n in names
    }
    fence = SimpleNamespace(tenant=object(), conversation_id=uuid4())
    proof = SimpleNamespace(connection_revisions=(service.binding,), evidence=lambda: {"check": 1})
    cmd = (
        "python",
        "scripts/generate_image.py",
        "--prompt",
        prompt,
        "--reference",
        names[0],
        "--reference",
        names[1],
    )

    async def read(db, ctx, cid, selected, *, lock):
        assert (
            ctx is fence.tenant and cid == fence.conversation_id and selected == set(names) and lock
        )
        return refs, data

    async def capture(provider, tree, params, raw):
        assert list(raw) == names
        return {
            "url": service.base_url + "/images/edits",
            "model": service.model,
            "prompt": prompt,
            "payload": [
                ["model", None, "text/plain", service.model],
                ["prompt", None, "text/plain", prompt],
                ["size", None, "text/plain", "auto"],
                *[
                    ["image[]", f"source-{i}.png", "image/png", refs[n].sha256]
                    for i, n in enumerate(names)
                ],
            ],
        }

    monkeypatch.setattr(sources, "read_inputs", read)
    monkeypatch.setattr(images, "capture", capture)
    first = await images.quote_image(None, fence, proof, cmd, {})
    assert list(first.references) == names
    assert first.request["references"] == [
        [n, str(refs[n].version), refs[n].sha256, str(refs[n].artifact)] for n in names
    ]
    refs[names[0]].version = uuid4()
    second = await images.quote_image(None, fence, proof, cmd, {})
    assert first.identity() != second.identity()


@pytest.mark.parametrize("transport_started", [False, True])
@pytest.mark.parametrize("position", [0, 1])
async def test_terminal_payment_only_releases_proven_unsent(db, transport_started, position):
    from app.models.execution_contract import Attempt, Effect
    from app.services.execution_contract.effects import mark_uncertain
    from app.services.execution_contract.operations import cancel_plans

    run, actor, fence = await owned(db)
    s = Fixture()
    prices = [images.Price(s, {"model": s.model, "prompt": n}, {}, n) for n in ("first", "second")]
    await images.create_batch(db, fence, actor, prices, s.until)
    await db.commit()
    for n in range(position + 1):
        quote, _, ask = await images.bind_item(db, fence, actor, prices[n], s.until, False)
        plan = SimpleNamespace(
            plan_id=None,
            plan={"quote": quote},
            request_id=actor.request_id,
            path_id=actor.path_id,
            plan_digest="c" * 64,
            call_id=str(n),
            state="approved",
        )
        if ask:
            await images.consent(db, plan)
        await db.commit()
        item, claim = await images.reserve_and_claim(
            db, fence, actor, plan, prices[n], Pins(fence.tenant)
        )
        await db.commit()
        link = await db.get_one(images.SkillCost, item)
        if n < position:
            link.transport_started = True
            await images.settle(
                db,
                item,
                claim.attempt_id,
                images.Receipt("first", Decimal(".034"), datetime.now(UTC).date(), b"image"),
            )
            await db.commit()
    link.transport_started = transport_started
    await db.commit()
    for _ in range(2):
        await mark_uncertain(db, run.id, fence.generation)
        await cancel_plans(db, actor.request_id)
        await db.commit()
        hold = await db.get_one(Reservation, link.reservation_id, populate_existing=True)
        assert hold.state == ("unknown" if transport_started else "released")
        assert bool(hold.reconciliation_ref) is not transport_started
        status = "unknown" if transport_started else "canceled"
        assert (await db.get_one(Effect, link.effect_id)).state == status
        assert (await db.get_one(Attempt, claim.attempt_id)).outcome == status
        assert (await db.get_one(ImageItem, item)).state == (
            "sent" if transport_started else "canceled"
        )
        assert await db.scalar(select(func.count()).select_from(ChargeLink)) == position
        assert (await db.scalar(select(func.sum(ChargeLink.amount))) or 0) == position * Decimal(
            ".034"
        )
        if not position:
            assert (
                await db.scalars(
                    select(Reservation.state).where(
                        Reservation.reservation_id != link.reservation_id
                    )
                )
            ).all() == ["released"]


@pytest.mark.parametrize("mutation", ["order", "damaged", "model", "provider", "preview_version"])
async def test_quote_preview_must_match_original_items(db, mutation):
    _, actor, fence = await owned(db)
    s = Fixture()
    prices = [images.Price(s, {"model": s.model, "prompt": n}, {}, n) for n in ("one", "two")]
    batch = await images.create_batch(db, fence, actor, prices, s.until)
    quote, expiry, _ = await images.bind_item(db, fence, actor, prices[0], s.until, False)
    group = await images.items(db, batch)
    if mutation == "order":
        group[0].preview, group[1].preview = group[1].preview, group[0].preview
    elif mutation == "damaged":
        group[0].preview = "invalid"
    else:
        quote[mutation] = "different"
    await db.flush()
    with pytest.raises(ContractError):
        await images.preview(db, quote, expiry)


async def test_waiting_preview_before_binding_remains_readable_only_for_old_quote(db):
    _, actor, fence = await owned(db)
    service = Fixture()
    price = images.Price(service, {"model": service.model, "prompt": "one"}, {}, "one")
    batch = await images.create_batch(db, fence, actor, [price], service.until)
    quote, expiry, _ = await images.bind_item(db, fence, actor, price, service.until, False)
    (item,) = await images.items(db, batch)
    expected = await images.preview(db, quote, expiry)
    legacy = expected["items"][0]
    assert "binding" not in legacy and "offer" not in legacy
    from app.security import cipher, key_provider

    item.preview = cipher.encrypt(json.dumps(legacy), key_provider.get_active_key())
    await db.flush()
    with pytest.raises(ContractError):
        await images.preview(db, quote, expiry)
    del quote["preview_version"]
    assert await images.preview(db, quote, expiry) == expected


async def test_provider_defaults_require_certification_and_honor_opt_out(monkeypatch):
    from app.config import _settings_from_env_file

    for key in (
        "SKILL_POLICY_MODE",
        "SKILL_INTERNAL_AUTO",
        "SKILL_IMAGE_CONSENT",
        "SKILL_IMAGE_PROVIDERS",
    ):
        monkeypatch.delenv(key, raising=False)
    defaults = _settings_from_env_file(None)
    monkeypatch.setattr(images, "settings", defaults)
    assert defaults.skill_policy_mode == "enforce"
    assert defaults.skill_internal_auto and defaults.skill_image_consent
    with pytest.raises(ContractError, match="provider_unavailable"):
        await images.provider(None, None)
    fixture = Fixture()
    fixture.engine = "sha256:" + "b" * 64
    monkeypatch.setattr(images, "provider_for", AsyncMock(return_value=fixture))
    assert await images.provider(None, None) is fixture
    for value in ("[]", '["other"]'):
        monkeypatch.setenv("SKILL_IMAGE_PROVIDERS", value)
        monkeypatch.setattr(images, "settings", _settings_from_env_file(None))
        with pytest.raises(ContractError, match="provider_unavailable"):
            await images.provider(None, None)
    monkeypatch.setenv("SKILL_IMAGE_PROVIDERS", '["fixture"]')
    monkeypatch.setenv("SKILL_IMAGE_CONSENT", "false")
    monkeypatch.setenv("SKILL_INTERNAL_AUTO", "false")
    monkeypatch.setenv("SKILL_POLICY_MODE", "legacy")
    off = _settings_from_env_file(None)
    monkeypatch.setattr(images, "settings", off)
    assert not off.skill_internal_auto and off.skill_policy_mode == "legacy"
    with pytest.raises(ContractError, match="provider_unavailable"):
        await images.provider(None, None)


@pytest.mark.parametrize("parallel", [False, True])
async def test_default_consent_does_not_reserve_or_send(db, monkeypatch, parallel):
    from app.config import _settings_from_env_file
    from app.models.execution_contract import Effect, ExecutionRequest
    from app.skills.execution import execution_plans as plans

    for key in (
        "SKILL_POLICY_MODE",
        "SKILL_INTERNAL_AUTO",
        "SKILL_IMAGE_CONSENT",
        "SKILL_IMAGE_PROVIDERS",
    ):
        monkeypatch.delenv(key, raising=False)
    defaults = _settings_from_env_file(None)
    monkeypatch.setattr(images, "settings", defaults)
    monkeypatch.setattr(plans, "settings", defaults)
    service = Fixture()
    service.engine = "sha256:" + "a" * 64
    monkeypatch.setattr(images, "provider_for", AsyncMock(return_value=service))
    _, actor, fence = await owned(db)
    request = await db.get_one(ExecutionRequest, actor.request_id)
    price = images.Price(
        await images.provider(db, fence), {"model": service.model, "prompt": "photo"}, {}, "photo"
    )
    plan = await plans.prepare(
        db,
        fence,
        actor,
        request,
        1,
        "turn:0:0",
        {"name": "execute_in_skill", "id": "photo", "args": {}},
        plans.Target({"profile": None}, True, image=price),
        [],
        company=await plans.policy_key(db, actor.tenant_id),
        parallel=parallel,
    )
    assert plan.state == "waiting" and plan.decision == "ASK"
    assert "transfer_and_cost" in plan.reasons
    with pytest.raises(ContractError):
        await images.reserve_and_claim(db, fence, actor, plan, price, Pins(fence.tenant))
    for model in (Effect, Reservation, ChargeLink):
        assert not await db.scalar(select(model))
