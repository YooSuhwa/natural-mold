import base64
import hashlib
import json
import os
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from types import SimpleNamespace
from uuid import uuid4

import httpx
import pytest
from sqlalchemy import select

from app.config import settings
from app.credentials.tenant_encryption import seal
from app.marketplace import skill_execution_profiles as intake
from app.marketplace.credential_requirements import upsert_binding
from app.models.credential import Credential
from app.models.execution_contract import Reservation
from app.models.skill import Skill
from app.seed.default_marketplace_skills import IMAGE_SKILL_REQUIREMENTS
from app.services.execution_contract.identity import ContractError
from app.skills.execution import skill_images as images
from app.skills.execution.skill_adapters.apimaster import APIMaster
from app.skills.intake.evidence import profile_hash
from tests.execution_contract.skill_packages import attach
from tests.execution_contract.test_skill_sequence import verified_chat

ROOT = "https://apimaster.ai/v1"
KEY = "a" * 64
ENGINE = os.environ.get("TEST_STUDIO_IMAGE", "sha256:" + "e" * 64)


@pytest.fixture
async def endpoint(db, tmp_path, monkeypatch):
    run, actor, fence = await verified_chat(db)
    run.run_source = "CHAT"
    run.metadata_json = {"skill_policy_mode": "enforce"}
    fence = replace(fence, skill_policy_mode="enforce")
    cred = Credential(
        id=uuid4(),
        tenant_id=run.tenant_id,
        org_id=run.org_id,
        user_id=run.user_id,
        definition_key="openai_compatible",
        name="test",
    )
    await seal(cred, {"base_url": ROOT, "api_key": "fixture-only"}, db=db)
    db.add(cred)
    await db.flush()
    ctx = SimpleNamespace(
        runtime_root=tmp_path / "skills",
        descriptors={},
        binding=(cred.id, cred.connection_revision),
    )
    verdicts = {}
    await attach(db, run, ctx, ctx, verdicts, "image-generation", "image", ENGINE)
    skill = await db.get_one(Skill, ctx.descriptors["image-generation"].id)
    skill.credential_requirements = IMAGE_SKILL_REQUIREMENTS
    await upsert_binding(
        db,
        skill=skill,
        context=fence.tenant,
        requirement_key="image_endpoint",
        credential_id=cred.id,
    )
    await db.commit()

    verdicts[skill.id] = replace(verdicts[skill.id], profile_digest=profile_hash(skill))

    async def read(db, fence, agent_id, skill, boundary=None):
        return verdicts.get(skill.id)

    monkeypatch.setattr(intake, "read_inspection", read)
    config = tmp_path / "contracts.json"
    contract = {
        "credential_id": str(cred.id),
        "revision": cred.connection_revision,
        "account": "test-account",
        "version": "signed-rate-1",
        "maximum_usd": "0.04",
        "expires_at": (datetime.now(UTC) + timedelta(hours=1)).isoformat(),
        "sizes": ["1024x1024", "1536x864"],
        "operations": ["generations", "edits"],
        "inline_result": True,
        "evidence_sha256": "b" * 64,
    }
    config.write_text(json.dumps([contract]))
    monkeypatch.setattr(settings, "skill_apimaster_contracts_file", str(config), raising=False)
    return SimpleNamespace(
        cred=cred,
        fence=fence,
        actor=actor,
        skill=skill,
        config=config,
        contract=contract,
        verdicts=verdicts,
        ctx=ctx,
        run=run,
    )


async def test_bound_provider_and_explicit_off(db, endpoint, monkeypatch):
    ctx = endpoint
    service = await images.provider(db, ctx.fence, agent_id=ctx.actor.actor_agent_id)
    assert service.binding == ctx.ctx.binding
    assert service.maximum == Decimal(".04")
    assert service.name == "apimaster" and service.engine == ENGINE
    assert "fixture-only" not in repr(service)
    assert not await db.scalar(select(Reservation))
    monkeypatch.setattr(settings, "skill_image_providers", frozenset())
    with pytest.raises(ContractError, match="provider_unavailable"):
        await images.provider(db, ctx.fence, agent_id=ctx.actor.actor_agent_id)


async def bound(db, ctx):
    return await images.provider(db, ctx.fence, agent_id=ctx.actor.actor_agent_id)


async def test_contract_replacement_and_revocation(db, endpoint, monkeypatch):
    ctx = endpoint
    original = await bound(db, ctx)
    for invalid in (
        [],
        [ctx.contract] * 2,
        *[
            [ctx.contract | {field: value}]
            for field, value in (
                ("revision", "other"),
                ("credential_id", str(uuid4())),
                ("maximum_usd", "0"),
                ("maximum_usd", 0.02),
                ("maximum_usd", "0.000000001"),
                ("maximum_usd", "NaN"),
                ("inline_result", False),
                ("evidence_sha256", ""),
                ("sizes", []),
                ("operations", ["other"]),
                ("expires_at", "2020-01-01T00:00:00Z"),
            )
        ],
    ):
        ctx.config.write_text(json.dumps(invalid))
        assert not await images.provider_available(db, ctx.fence, ctx.actor.actor_agent_id)
    ctx.config.write_text(json.dumps([ctx.contract | {"version": "changed"}]))
    assert (await bound(db, ctx)).rate != original.rate
    ctx.config.write_text(json.dumps([ctx.contract]))
    assert (await bound(db, ctx)).rate == original.rate
    ctx.config.unlink()
    assert not await images.provider_available(db, ctx.fence, ctx.actor.actor_agent_id)


async def test_cross_owner_agent_and_inspection(db, endpoint):
    ctx = endpoint
    assert not await images.provider_available(db, ctx.fence, uuid4())
    for field in ("user_id", "org_id", "tenant_id"):
        other = replace(ctx.fence, tenant=replace(ctx.fence.tenant, **{field: uuid4()}))
        assert not await images.provider_available(db, other, ctx.actor.actor_agent_id)
    proof = ctx.verdicts.pop(ctx.skill.id)
    assert not await images.provider_available(db, ctx.fence, ctx.actor.actor_agent_id)
    ctx.verdicts[ctx.skill.id] = replace(proof, connection_revisions=((ctx.cred.id, "stale"),))
    assert not await images.provider_available(db, ctx.fence, ctx.actor.actor_agent_id)
    ctx.verdicts[ctx.skill.id] = proof
    assert await bound(db, ctx)
    ctx.cred.status = "revoked"
    await db.flush()
    assert not await images.provider_available(db, ctx.fence, ctx.actor.actor_agent_id)


@pytest.mark.parametrize(
    ("fields", "hosts"),
    [
        ({"base_url": ROOT + "/other"}, None),
        ({"base_url": "https://example.com/v1"}, None),
        ({"api_key": ""}, None),
        ({"image_model": "other"}, None),
        ({}, ["other.example"]),
    ],
)
async def test_binding_is_not_a_provider_redirect(db, endpoint, fields, hosts):
    ctx = endpoint
    rev = ctx.cred.updated_at
    await seal(ctx.cred, {"base_url": ROOT, "api_key": "fixture-only"} | fields, db=db)
    ctx.cred.allowed_hosts = hosts
    ctx.cred.keep_connection_revision(rev)
    await db.flush()
    assert ctx.cred.connection_revision == ctx.contract["revision"]
    assert not await images.provider_available(db, ctx.fence, ctx.actor.actor_agent_id)


def picture(color="red"):
    import io

    from PIL import Image

    stream = io.BytesIO()
    Image.new("RGB", (8, 8), color).save(stream, "PNG")
    return stream.getvalue()


@pytest.fixture
def wire(monkeypatch):
    from app.outbound.client import outbound_http_client
    from app.services import image_model_wire

    headers = {"X-Image-Submission-Id": "submission", "X-Original-Request-Id": "original"}
    w = SimpleNamespace(
        history=[],
        post=headers.copy(),
        receipt=headers.copy(),
        result=headers.copy(),
        billing={"final": True, "net_amount": "0.034"},
        status="accepted",
        code=200,
        body={"data": [{"b64_json": base64.b64encode(picture()).decode()}]},
        lost=False,
    )

    def handle(request):
        w.history.append(request)
        assert request.headers["authorization"] == "Bearer fixture-only"
        assert request.headers["Idempotency-Key"] == getattr(w, "key", KEY)
        if request.method == "POST":
            if w.lost:
                raise httpx.ReadTimeout("lost")
            return httpx.Response(200, headers=w.post, json=getattr(w, "inline", None))
        assert request.method == "GET"
        if str(request.url) == ROOT + "/image-submissions/by-key":
            return httpx.Response(
                w.code,
                headers=w.receipt,
                json={
                    "data": {
                        **getattr(w, "extra", {}),
                        "status": w.status,
                        "customer_billing": w.billing,
                    }
                },
            )
        assert str(request.url) == ROOT + "/image-submissions/by-key/response"
        return httpx.Response(200, headers=w.result, json=w.body)

    def client(**kwargs):
        assert kwargs["https_only"] and kwargs["ssrf_guard"]
        assert not kwargs["environment_proxies"] and not kwargs["follow_redirects"]
        return outbound_http_client(**kwargs, transport=httpx.MockTransport(handle))

    monkeypatch.setattr(image_model_wire, "outbound_http_client", client)
    return w


def generation():
    body = {"model": "gpt-image-2", "prompt": "자전거", "size": "1024x1024"}
    return {
        "url": ROOT + "/images/generations",
        "model": body["model"],
        "prompt": body["prompt"],
        "references": [],
        "payload": body,
    }


async def test_submit_once_and_read_by_key(db, endpoint, wire):
    provider = await bound(db, endpoint)
    request = generation()
    for change in (
        {"url": "https://example.com"},
        {"model": "other"},
        {"prompt": "other"},
        *[
            {"payload": request["payload"] | v}
            for v in ({"n": 2}, {"size": "2048x2048"}, {"prompt": "other"}, {"model": "other"})
        ],
    ):
        with pytest.raises(ContractError):
            await provider.send(KEY, request | change, {})
    assert not wire.history
    receipt = await provider.send(KEY, request, {})
    assert (
        receipt.amount == Decimal("0.034")
        and receipt.data == picture()
        and receipt.ref == "submission"
    )
    assert json.loads(wire.history[0].content) == request["payload"]
    assert await provider.lookup(KEY) == receipt
    assert [r.method for r in wire.history] == ["POST", "GET", "GET", "GET", "GET"]


async def test_timeout_never_reposts(db, endpoint, wire):
    provider = await bound(db, endpoint)
    wire.lost = True
    with pytest.raises(httpx.ReadTimeout):
        await provider.send(KEY, generation(), {})
    for code in (202, 302, 404, 410, 500):
        wire.code = code
        assert await provider.lookup(KEY) is None
    wire.code = 200
    receipt = await provider.lookup(KEY)
    assert receipt is not None
    assert receipt.amount == Decimal("0.034")
    assert sum(r.method == "POST" for r in wire.history) == 1


async def test_uncertain_amount_or_identity_cannot_release_funds(db, endpoint, wire):
    provider = await bound(db, endpoint)
    for state in (
        "pending",
        "submitting",
        "acceptance_unknown",
        "not_accepted",
        "closed_retry_allowed",
    ):
        wire.status = state
        assert await provider.lookup(KEY) is None
    wire.status = "accepted"
    for amount in ("-0.04", "0.000000001", "inf", "NaN", 0.034, True, "1e-1", None):
        wire.billing["net_amount"] = amount
        assert await provider.lookup(KEY) is None
    wire.billing = {"final": False, "net_amount": "0"}
    assert await provider.lookup(KEY) is None
    wire.billing = {"final": True, "net_amount": "0.052"}
    wire.receipt = {}
    assert await provider.lookup(KEY) is None
    wire.receipt = wire.result.copy()
    wire.post["X-Image-Submission-Id"] = "other"
    with pytest.raises(ContractError, match="provider_unknown"):
        await provider.send(KEY, generation(), {})
    assert not any(str(r.url).endswith("/response") for r in wire.history)
    for record in ({"url": "https://example.com/result"}, {"b64_json": "%%%%"}):
        wire.body = {"data": [record]}
        receipt = await provider.lookup(KEY)
        assert receipt is not None
        assert receipt.amount == Decimal(".052") and receipt.data == b""
    wire.result["X-Original-Request-Id"] = "other"
    wire.body = {"data": [{"b64_json": base64.b64encode(picture()).decode()}]}
    receipt = await provider.lookup(KEY)
    assert receipt is not None
    assert receipt.data == b""
    assert all(r.url.host == "apimaster.ai" for r in wire.history)


@pytest.mark.parametrize("count", [1, 2])
async def test_original_edit_to_multipart(db, endpoint, wire, count):
    from email import policy
    from email.parser import BytesParser

    if not os.getenv("TEST_STUDIO_IMAGE"):
        pytest.skip("TEST_STUDIO_IMAGE required")
    provider = await bound(db, endpoint)
    script = "scripts/generate_image.py"
    tree = {script: (endpoint.ctx.runtime_root / "image-generation" / script).read_bytes()}
    files = {f"private-{i}.png": picture(color) for i, color in enumerate(["red", "green"][:count])}
    request = await images.capture(
        provider,
        tree,
        {"prompt": "하늘만 수정", "model": None, "image_size": "1K", "aspect_ratio": "16:9"},
        files,
    )
    request["references"] = [
        [n, str(uuid4()), hashlib.sha256(data).hexdigest(), str(uuid4())]
        for n, data in files.items()
    ]
    with pytest.raises(ContractError):
        await provider.send(KEY, request, files | {"private-0.png": picture("blue")})
    assert not wire.history
    assert (await provider.send(KEY, request, files)).data == picture()
    posted = wire.history[0]
    assert str(posted.url) == ROOT + "/images/edits" and b"private-" not in posted.content
    msg = BytesParser(policy=policy.default).parsebytes(
        ("Content-Type: " + posted.headers["Content-Type"] + "\r\n\r\n").encode() + posted.content
    )
    parts = list(msg.iter_parts())
    payloads: list[bytes] = []
    for part in parts:
        payload = part.get_payload(decode=True)
        assert isinstance(payload, bytes)
        payloads.append(payload)
    assert payloads[3:] == list(files.values())
    assert [
        [
            part.get_param("name", header="content-disposition"),
            part.get_filename(),
            part.get_content_type(),
            hashlib.sha256(payload).hexdigest() if part.get_filename() else payload.decode(),
        ]
        for part, payload in zip(parts, payloads, strict=True)
    ] == request["payload"]


async def test_validate_data_before_claim(db, endpoint):
    service = await bound(db, endpoint)
    data = b"\x89PNG\r\n\x1a\ntruncated"
    sha = hashlib.sha256(data).hexdigest()
    request = generation() | {
        "url": ROOT + "/images/edits",
        "references": [["ref.png", "v", sha, "id"]],
        "payload": [
            ["model", None, "text/plain", "gpt-image-2"],
            ["prompt", None, "text/plain", "자전거"],
            ["size", None, "text/plain", "1024x1024"],
            ["image", "source-0.png", "image/png", sha],
        ],
    }
    assert not service.accepts(request, {"ref.png": data})
    assert not await db.scalar(select(Reservation))


async def test_only_exact_terminal_rejection_is_unsent(db, endpoint, wire):
    provider = await bound(db, endpoint)
    assert isinstance(provider, APIMaster)
    service = replace(provider, recovery_day=datetime.now(UTC).date())
    wire.status = "not_accepted"
    wire.billing = {"final": True, "net_amount": "0.00000000"}
    assert not await service.rejection(KEY)
    proof = {
        "acceptance_final": True,
        "billing_status": "final_zero",
        "retry_safe": True,
        "new_submission_safe": True,
        "billing_final": True,
        "net_charge": 0,
    }
    for key in proof:
        wire.extra = {k: v for k, v in proof.items() if k != key}
        assert not await service.rejection(KEY)
    wire.extra = proof
    assert await service.rejection(KEY)
    wire.status = "closed_retry_allowed"
    assert not await service.rejection(KEY)
    wire.status = "not_accepted"
    wire.billing["net_amount"] = "0.001"
    assert not await service.rejection(KEY)
    assert all(r.method == "GET" for r in wire.history)
    with pytest.raises(ContractError):
        await service.send(KEY, generation(), {})


async def test_receipt_only_never_retrieves_picture(db, endpoint, wire):
    provider = await bound(db, endpoint)
    assert isinstance(provider, APIMaster)
    service = replace(provider, recovery_day=datetime.now(UTC).date())
    wire.extra = {"billing_final": False}
    assert await service.lookup(KEY) is None
    wire.extra = {}
    wire.billing["currency"] = "EUR"
    assert await service.lookup(KEY) is None
    wire.billing["currency"] = "USD"
    receipt = await service.lookup(KEY)
    assert receipt is not None
    assert receipt.amount == Decimal(".034") and receipt.data == b""
    assert all(str(r.url).endswith("/by-key") for r in wire.history)


@pytest.mark.parametrize("unsent", [False, True])
async def test_operator_reconciles_only_original_binding_after_stop(
    db, endpoint, wire, monkeypatch, unsent
):
    from app.authz.execution_access import Pins
    from app.models.execution_contract import ChargeLink, Effect
    from app.services.skill_receipts import lookup_unknown
    from app.skills.execution import execution_plans as plans

    ctx = endpoint
    ctx.run.run_source = "CHAT"
    ctx.run.metadata_json = {"skill_policy_mode": "enforce"}
    await db.commit()
    actor, req, epoch = await plans.authorize(db, ctx.fence, "prepare")
    provider = await bound(db, ctx)
    price = images.Price(provider, generation(), {}, "자전거")
    target = plans.Target(
        {
            "profile": None,
            "connection": [[str(ctx.cred.id), ctx.cred.connection_revision]],
            "price": price.identity(),
            "runner": ["image", 1, provider.engine],
        },
        True,
        image=price,
        expires=provider.until,
    )
    plan = await plans.prepare(
        db,
        ctx.fence,
        actor,
        req,
        epoch,
        "turn:0:0",
        {"id": "call", "name": "execute_in_skill", "args": {"command": "test"}},
        target,
        [],
        company=await plans.policy_key(db, actor.tenant_id),
    )
    assert plan.decision == "ASK"
    assert "fixture-only" not in json.dumps(plan.plan)
    assert not await db.scalar(select(Reservation)) and not wire.history
    plan.state = "approved"
    await images.consent(db, plan)
    await db.commit()
    item_id, claim = await images.reserve_and_claim(
        db, ctx.fence, actor, plan, price, Pins(ctx.fence.tenant)
    )
    link = await db.get_one(images.SkillCost, item_id)
    link.transport_started = True
    await images.settle(db, item_id, claim.attempt_id, None)
    await db.commit()
    wire.key = claim.provider_ref
    assert wire.key
    assert actor.org_id is not None and actor.org_id == ctx.run.org_id
    params = db, actor.tenant_id, actor.org_id, item_id
    monkeypatch.setattr(settings, "skill_image_consent", False)
    monkeypatch.setattr(settings, "skill_image_providers", frozenset())
    ctx.config.write_text(json.dumps([ctx.contract | {"version": "new"}]))
    with pytest.raises(ContractError):
        await lookup_unknown(*params, confirm_unsent=unsent)
    assert not wire.history
    ctx.config.write_text(
        json.dumps([ctx.contract | {"lookup_only": True}, ctx.contract | {"version": "new"}])
    )
    wire.status = "acceptance_unknown"
    assert not await lookup_unknown(*params, confirm_unsent=unsent)
    hold = await db.get_one(Reservation, link.reservation_id)
    assert hold.state == "unknown"
    if unsent:
        wire.status = "not_accepted"
        wire.billing = {"final": True, "net_amount": "0"}
        wire.extra = {
            "acceptance_final": True,
            "billing_status": "final_zero",
            "retry_safe": True,
            "new_submission_safe": True,
            "billing_final": True,
            "net_charge": 0,
        }
        assert not await lookup_unknown(*params)
    else:
        wire.status = "accepted"
    for _ in range(2):
        assert await lookup_unknown(*params, confirm_unsent=unsent)
    effect = await db.get_one(Effect, link.effect_id, populate_existing=True)
    await db.refresh(hold)
    assert [r.method for r in wire.history] == ["GET"] * (3 if unsent else 2)
    if unsent:
        assert effect.state == "canceled" and hold.state == "released"
        assert "apimaster_not_accepted" in hold.reconciliation_ref
        assert not await db.scalar(select(ChargeLink))
    else:
        assert effect.state == "completed" and hold.actual_amount == Decimal(".034")
        assert (await db.scalars(select(ChargeLink.amount))).all() == [Decimal(".034")]


@pytest.mark.parametrize("mode", ["compare", "legacy"])
async def test_legacy_runner_never_receives_apimaster_key(tmp_path, monkeypatch, mode):
    from app.agent_runtime.skill_executor import _create_skill_execute_tool
    from app.marketplace.skill_runtime import (
        ResolvedCredential,
        SkillRuntimeDescriptor,
        SkillToolContext,
    )

    monkeypatch.setattr(settings, "skill_policy_mode", mode)
    monkeypatch.setattr(settings, "skill_sandbox_enabled", False)
    slug = "image-generation"
    root = tmp_path / slug
    (root / "scripts").mkdir(parents=True)
    (root / "scripts" / "check.py").write_text("print('executed')")
    rc = ResolvedCredential(
        uuid4(),
        "openai_compatible",
        {"api_key": "IMAGE_API_KEY", "base_url": "IMAGE_API_BASE_URL"},
        {"api_key": "fixture-only", "base_url": ROOT},
    )
    ctx = SkillToolContext(
        "test",
        tmp_path / "out",
        tmp_path,
        {
            slug: SkillRuntimeDescriptor(
                uuid4(), slug, slug, "", root, root, credential_bindings={"image_endpoint": rc}
            )
        },
        tenant_id=uuid4(),
    )
    result = await _create_skill_execute_tool(ctx).ainvoke(
        {
            "skill_directory": "/runtime/test/skills/image-generation/",
            "command": "python scripts/check.py",
        }
    )
    assert result.startswith("Error:") and "사진 전송" in result and "executed" not in result


async def test_approved_identity_cannot_survive_key_or_price_change(db, endpoint, monkeypatch):
    ctx = endpoint
    original = await bound(db, ctx)
    price = images.Price(original, generation(), {}, "자전거")
    batch = await images.create_batch(db, ctx.fence, ctx.actor, [price, price], original.until)
    await db.commit()
    ctx.config.write_text(json.dumps([ctx.contract | {"maximum_usd": "0.041"}]))
    with pytest.raises(ContractError, match="quote_expired"):
        await images.prepared_offer(db, ctx.fence, ctx.actor.credential_subject_user_id)
    ctx.config.write_text(json.dumps([ctx.contract]))
    rev = ctx.cred.updated_at
    await seal(ctx.cred, {"api_key": "rotated", "base_url": ROOT}, db=db)
    ctx.cred.keep_connection_revision(rev)
    await db.commit()
    assert ctx.cred.connection_revision == ctx.contract["revision"]
    with pytest.raises(ContractError, match="quote_expired"):
        await images.prepared_offer(db, ctx.fence, ctx.actor.credential_subject_user_id)
    assert batch.state == "prepared" and not await db.scalar(select(Reservation))


async def test_original_inline_requires_matching_submission_and_final_amount(db, endpoint, wire):
    service = await bound(db, endpoint)
    wire.inline = wire.body
    receipt = await service.send(KEY, generation(), {})
    assert receipt.data == picture() and receipt.amount == Decimal(".034")
    assert [r.method for r in wire.history] == ["POST", "GET"]
    wire.receipt["X-Original-Request-Id"] = "other"
    with pytest.raises(ContractError, match="provider_unknown"):
        await service.send(KEY, generation(), {})


async def test_config_with_duplicate_cap_or_unreviewed_results_is_rejected(db, endpoint):
    ctx = endpoint
    for invalid in [
        json.dumps([ctx.contract]).replace('"maximum_usd":', '"maximum_usd": "4", "maximum_usd":'),
        "[" * 3000,
        json.dumps([ctx.contract | {"lookup_only": True}]),
    ]:
        ctx.config.write_text(invalid)
        assert not await images.provider_available(db, ctx.fence, ctx.actor.actor_agent_id)


@pytest.mark.parametrize("provider", ["openai", "openrouter", "openai_compatible"])
async def test_registered_image_model(db, endpoint, wire, monkeypatch, provider):
    from app.models.model import Model

    ctx = endpoint
    chat = provider == "openrouter"
    base = {
        "openai": "https://api.openai.com/v1",
        "openrouter": "https://openrouter.ai/api/v1",
        "openai_compatible": "https://gateway.example/v1",
    }[provider]
    name = "openai/image" if chat else "gpt-image-1"
    model = Model(
        provider=provider,
        model_name=name,
        display_name="Pictures",
        output_modalities=["image"],
        base_url=base,
        tenant_id=ctx.run.tenant_id,
    )
    from app.models.organization import Tenant

    tenant = await db.get_one(Tenant, ctx.run.tenant_id)
    db.add(model)
    await seal(ctx.cred, {"base_url": base, "image_model": name, "api_key": "fixture-only"}, db=db)
    await db.flush()
    proof = ctx.verdicts[ctx.skill.id]
    ctx.verdicts[ctx.skill.id] = replace(
        proof, connection_revisions=((ctx.cred.id, ctx.cred.connection_revision),)
    )
    config = ctx.config.with_name("image-models.json")
    rate = {
        k: v for k, v in ctx.contract.items() if k not in ("credential_id", "revision", "account")
    }
    rate.update(
        model_id=str(model.id),
        base_url=base,
        model=name,
        provider=provider,
        operations=["chat"] if chat else ["generations", "edits"],
        fixed_usd="0.03",
        idempotency_verified=True,
    )
    config.write_text(json.dumps([rate]))
    monkeypatch.setattr(settings, "image_model_contracts_file", str(config), raising=False)
    assert not await images.provider_available(db, ctx.fence, ctx.actor.actor_agent_id)
    tenant.settings = {
        **(tenant.settings or {}),
        "model_orgs": {str(model.id): [str(ctx.run.org_id)]},
    }
    await db.flush()
    service = await bound(db, ctx)
    assert service.model == name and service.name == provider and service.maximum == Decimal("0.04")
    req = generation()
    req.update(model=name, url=base + ("/chat/completions" if chat else "/images/generations"))
    req["payload"]["model"] = name
    wire.inline = wire.body
    if chat:
        req["payload"] = {
            "model": name,
            "modalities": ["image", "text"],
            "messages": [{"role": "user", "content": req["prompt"]}],
        }
        url = "data:image/png;base64," + base64.b64encode(picture()).decode()
        wire.inline = {"choices": [{"message": {"images": [{"image_url": {"url": url}}]}}]}
    assert service.accepts(req, {})
    assert not service.accepts(req | {"url": ROOT + "/images/generations"}, {})
    assert not service.accepts(req | {"model": "another"}, {})
    receipt = await service.send(KEY, req, {})
    assert receipt.data == picture() and receipt.amount == Decimal("0.03")
    assert await service.lookup(KEY) is None and len(wire.history) == 1
    wire.inline = {"data": [{"url": "https://example.org/image"}]}
    with pytest.raises(ContractError, match="provider_unknown"):
        await service.send(KEY, req, {})
    assert len(wire.history) == 2
    for attr, value in [
        ("is_visible", False),
        ("output_modalities", ["text"]),
        ("base_url", ROOT),
        ("provider", "other"),
    ]:
        original = getattr(model, attr)
        setattr(model, attr, value)
        await db.flush()
        assert not await images.provider_available(db, ctx.fence, ctx.actor.actor_agent_id)
        setattr(model, attr, original)
    await db.flush()
    assert await bound(db, ctx)
    monkeypatch.setattr(settings, "skill_image_providers", frozenset({"apimaster"}))
    assert not await images.provider_available(db, ctx.fence, ctx.actor.actor_agent_id)
    assert len(wire.history) == 2

    from pydantic import SecretStr

    from app.services import image_model_connection
    from app.services.execution_contract.identity import digest

    monkeypatch.setattr(settings, "skill_image_providers", None)
    for invalid in ({"fixed_usd": "0.05"}, {"idempotency_verified": False}, {"lookup_only": True}):
        config.write_text(json.dumps([rate | invalid]))
        assert not await images.provider_available(db, ctx.fence, ctx.actor.actor_agent_id)
    config.write_text(json.dumps([rate | {"lookup_only": True}]))
    day = datetime.now(UTC).date()
    recovered = await image_model_connection.connect(
        db,
        ctx.fence.tenant,
        service.binding,
        ENGINE,
        base,
        name,
        SecretStr("fixture-only"),
        recovery=(day, service.rate, digest([service.name, service.account])),
    )
    assert recovered and not recovered.accepts(req, {})
    final = {
        "credential_id": str(ctx.cred.id),
        "revision": ctx.cred.connection_revision,
        "model_id": str(model.id),
        "submission_id": "unique",
        "request_key": KEY,
        "amount_usd": "0.03",
        "billing_final": True,
        "acceptance_final": True,
        "evidence_sha256": "f" * 64,
        "status": "accepted",
    }
    results = config.with_name("results.json")
    monkeypatch.setattr(settings, "image_model_results_file", str(results))
    for rows in [
        [final, final],
        [final | {"request_key": "d" * 64}],
        [final | {"revision": "changed"}],
        [final | {"model_id": str(uuid4())}],
    ]:
        results.write_text(json.dumps(rows))
        assert not await recovered.lookup(KEY) and not await recovered.rejection(KEY)
    results.write_text(json.dumps([final]))
    assert await recovered.lookup(KEY) == images.Receipt("unique", Decimal(".03"), day, b"")
    assert not await recovered.rejection(KEY)
    results.write_text(json.dumps([final | {"status": "not_accepted", "amount_usd": "0"}]))
    assert await recovered.rejection(KEY) and not await recovered.lookup(KEY)
    assert len(wire.history) == 2
