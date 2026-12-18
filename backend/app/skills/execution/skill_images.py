"""One image, one S0 effect. Only a verified server provider may own transport."""

import hashlib
import io
import json
import re
from dataclasses import dataclass, replace
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Protocol
from uuid import UUID, uuid5

from langchain_core.tools import tool
from PIL import Image
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError

from app.agent_runtime.protocol_redaction import redact_protocol_data
from app.authz.execution_access import utc
from app.chat_recovery.fence import current_run_fence, open_run_session
from app.config import settings
from app.models.execution_contract import Attempt, Effect, Reservation
from app.models.skill_execution import ImageBatch, ImageItem, SkillCost
from app.security import cipher, skill_image_preview
from app.services.document_studio import sources
from app.services.execution_contract import budget
from app.services.execution_contract.effects import Intent, plan_effect
from app.services.execution_contract.identity import ContractError, digest
from app.services.execution_contract.settlement import Evidence, Line, reconcile
from app.skills.execution import execution_plans as p
from app.skills.execution.skill_adapters import isolated


class Reference(BaseModel):
    model_config = ConfigDict(extra="forbid")
    filename: str = Field(min_length=1, max_length=180)
    version_id: UUID


class Picture(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    prompt: str = Field(min_length=1, max_length=2000)
    model: str = Field(min_length=1, max_length=120)
    aspect_ratio: str = Field(min_length=1, max_length=20)
    image_size: str = Field(min_length=1, max_length=20)
    references: list[Reference] = Field(max_length=4)


@dataclass(frozen=True)
class Receipt:
    ref: str
    amount: Decimal
    day: date
    data: bytes


class Provider(Protocol):
    name: str
    account: str
    binding: tuple[UUID, str]
    base_url: str
    model: str
    engine: str
    rate: str
    maximum: Decimal
    until: datetime

    def accepts(self, request: dict, files: dict[str, bytes]) -> bool: ...
    async def send(self, key: str, request: dict, files: dict[str, bytes]) -> Receipt: ...
    async def lookup(self, key: str) -> Receipt | None: ...


async def provider_for(db, fence, *, agent_id=None, recovery=None) -> Provider | None:
    from app.skills.execution.skill_image_provider import resolve

    if not (settings.skill_apimaster_contracts_file or settings.image_model_contracts_file):
        return None
    allowed = settings.skill_image_providers
    if recovery is None and allowed is not None and not allowed:
        return None
    return await resolve(db, fence, agent_id, recovery)


async def provider_available(db, fence, agent_id) -> bool:
    try:
        await provider(db, fence, agent_id=agent_id)
    except ContractError:
        return False
    return True


async def provider(db, fence, *, agent_id=None) -> Provider:
    p.require(settings.skill_image_consent, "provider_unavailable")
    service = await provider_for(db, fence, agent_id=agent_id)
    if (
        not service
        or not service.name
        or (
            settings.skill_image_providers is not None
            and service.name not in settings.skill_image_providers
        )
        or not re.fullmatch(r"https://[A-Za-z0-9.-]+(?:/[A-Za-z0-9._-]+)*", service.base_url)
        or any(segment in (".", "..") for segment in service.base_url.split("/"))
        or (
            ("openrouter.ai" in service.base_url.lower() or service.name.lower() == "openrouter")
            and service.base_url != "https://openrouter.ai/api/v1"
        )
        or not re.fullmatch(r"sha256:[0-9a-f]{64}", service.engine)
        or not service.rate
        or not service.account
        or budget.money(service.maximum) <= 0
    ):
        raise ContractError("provider_unavailable")
    p.require(utc(service.until) > datetime.now(UTC), "quote_expired")
    return service


@dataclass(frozen=True)
class Price:
    service: Provider
    request: dict
    references: dict[str, bytes]
    summary: str
    inspection_digest: str | None = None

    @property
    def engine(self):
        return self.service.engine

    @property
    def destination(self):
        return self.request["url"]

    def identity(self):
        s = self.service
        return [
            s.name,
            p.fingerprint(s.account),
            str(s.binding[0]),
            s.binding[1],
            s.engine,
            p.fingerprint(self.request),
            s.rate,
            format(s.maximum, ".8f"),
            "USD",
            utc(s.until).isoformat(),
            self.inspection_digest,
        ]


_CAPTURE = """
import sys,json,os,runpy,inspect,email.parser,email.policy
from pathlib import Path
s=json.loads(Path('/job/config').read_text())
os.environ.clear()
os.environ.update(IMAGE_API_BASE_URL=s['base'],IMAGE_MODEL=s['default'])
mod=runpy.run_path('scripts/generate_image.py')
adapter=mod['OpenAICompatibleAdapter']()
def capture(url,*,headers,payload,timeout,max_attempts=3):
    if isinstance(payload,bytes):
        if max_attempts!=1: sys.exit(1)
        head=('Content-Type: '+headers['Content-Type']+'\\r\\n\\r\\n').encode()
        msg=email.parser.BytesParser(policy=email.policy.default).parsebytes(head+payload)
        import hashlib
        payload=[[part.get_param('name',header='content-disposition'),part.get_filename(),
            part.get_content_type(),hashlib.sha256(part.get_payload(decode=True)).hexdigest()
            if part.get_filename() else part.get_payload(decode=True).decode('utf-8')]
            for part in msg.iter_parts()]
    print(json.dumps(dict(url=url,payload=payload,model=adapter._model_for_request(s['model']),prompt=prompt)))
    sys.exit()
if tuple(inspect.signature(mod['_post_json']).parameters)!=\
 ('url','headers','payload','timeout','max_attempts'):
    sys.exit(1)
adapter.generate.__globals__['_post_json']=capture
prompt=mod['prepare_prompt'](s['prompt'])
adapter.generate(prompt=prompt,model=s['model'],aspect_ratio=s['aspect_ratio'],
 image_size=s['image_size'],timeout=30,references=(Path('/job/files'),
 s['files']) if s['files'] else None)
"""


async def capture(service, tree, params, raw):
    script = "scripts/generate_image.py"
    original = (
        Path(__file__).parents[2] / "seed" / "system_skill_packages" / "image-generation" / script
    )
    p.require(tree.get(script) == original.read_bytes())
    with TemporaryDirectory() as folder:
        root = Path(folder)
        isolated.stage(
            root,
            {
                "config": json.dumps(
                    {
                        **params,
                        "base": service.base_url,
                        "default": service.model,
                        "files": list(raw),
                    }
                ).encode()
            },
        )
        isolated.stage(root / "package", {script: tree[script]})
        isolated.stage(root / "files", raw)
        return json.loads(await isolated.container(service.engine, root, [], launcher=_CAPTURE))


async def quote_image(db, fence, proof, cmd, tree, *, agent_id=None):
    p.require(cmd[1] == "scripts/generate_image.py" and len(cmd) % 2 == 0)
    params = {"model": None, "image_size": "1K", "aspect_ratio": None}
    names = []
    seen = set()
    for k, v in zip(cmd[2::2], cmd[3::2], strict=True):
        if k == "--reference":
            p.require(
                Path(v).name == v and not v.startswith(".") and v not in names and len(names) < 4
            )
            names.append(v)
        else:
            p.require(
                k in {"--prompt", "--model", "--image-size", "--aspect-ratio"} and k not in seen
            )
            seen.add(k)
            params[k[2:].replace("-", "_")] = v
    p.require("--prompt" in seen and 0 < len(params["prompt"].strip()) <= 2000)
    refs, raw = (
        await sources.read_inputs(db, fence.tenant, fence.conversation_id, set(names), lock=True)
        if names
        else ({}, {})
    )
    if not proof.connection_revisions:
        raise ContractError("connection_required")
    service = await provider(db, fence, agent_id=agent_id)
    p.require(proof.connection_revisions == (service.binding,))
    request = await capture(service, tree, params, {n: raw[n] for n in names})
    request["references"] = [
        [n, str(refs[n].version), refs[n].sha256, str(refs[n].artifact)] for n in names
    ]
    p.require(
        request["url"]
        in {
            service.base_url + "/" + path
            for path in ("images/generations", "images/edits", "chat/completions")
        }
        and service.accepts(request, {n: raw[n] for n in names})
    )
    if names:
        p.require(request["url"] == service.base_url + "/images/edits")
        parts = request["payload"]
        p.require(
            len(parts) == 3 + len(names)
            and parts[0] == ["model", None, "text/plain", request["model"]]
            and parts[1] == ["prompt", None, "text/plain", request["prompt"]]
            and parts[2][:3] == ["size", None, "text/plain"]
        )
        for index, n in enumerate(names):
            ext = Path(n).suffix[1:].lower()
            mime = {
                "png": "image/png",
                "jpg": "image/jpeg",
                "jpeg": "image/jpeg",
                "webp": "image/webp",
            }.get(ext)
            suffix = "jpg" if ext == "jpeg" else ext
            p.require(
                mime
                and parts[index + 3]
                == [
                    "image" if len(names) == 1 else "image[]",
                    f"source-{index}.{suffix}",
                    mime,
                    hashlib.sha256(raw[n]).hexdigest(),
                ]
            )
    else:
        p.require(request["url"] != service.base_url + "/images/edits")
    summary = redact_protocol_data("input", request["prompt"])
    p.require(summary == request["prompt"] and summary)
    return Price(service, request, {n: raw[n] for n in names}, summary, digest(proof.evidence()))


async def items(db, batch):
    return (
        await db.scalars(
            select(ImageItem)
            .filter_by(batch_id=batch.batch_id)
            .order_by(ImageItem.position)
            .with_for_update()
        )
    ).all()


async def ensure_available(db, service):
    excess = await db.scalar(
        select(SkillCost.item_id)
        .join(Reservation, Reservation.reservation_id == SkillCost.reservation_id)
        .where(
            SkillCost.provider == digest([service.name, service.account]),
            Reservation.actual_amount > Reservation.max_amount,
        )
        .limit(1)
    )
    p.require(not excess, "provider_suspended")


def _offer_key(service: Provider) -> str:
    return digest(
        [
            service.name,
            service.base_url,
            p.fingerprint(service.account),
            str(service.binding[0]),
            service.binding[1],
            service.engine,
            service.rate,
            format(service.maximum, ".8f"),
            utc(service.until).isoformat(),
        ]
    )


async def create_batch(db, fence, actor, prices, expiry):
    first = prices[0]
    s = first.service
    await ensure_available(db, s)
    p.require(
        1 <= len(prices) <= 2
        and all(
            q.identity()[:5] == first.identity()[:5]
            and q.identity()[6:] == first.identity()[6:]
            and q.request["model"] == first.request["model"]
            for q in prices
        )
    )
    batch = ImageBatch(
        **p.scope(fence),
        request_id=actor.request_id,
        path_id=actor.path_id,
        maximum=s.maximum * len(prices),
        currency="USD",
        rate_version=s.rate,
        expires_at=min(expiry, utc(s.until)),
        state="prepared",
    )
    db.add(batch)
    await db.flush()
    for i, q in enumerate(prices):
        fingerprint = digest(q.identity())
        preview = {
            "binding": [str(batch.batch_id), i, fingerprint],
            "offer": _offer_key(q.service),
            "provider": s.name,
            "model": q.request["model"],
            "summary": q.summary,
            "max": format(s.maximum, ".8f"),
            "reference_files": list(q.references),
        }
        db.add(
            ImageItem(
                **p.scope(fence),
                batch_id=batch.batch_id,
                position=i,
                maximum=s.maximum,
                state="unused",
                fingerprint=fingerprint,
                preview=skill_image_preview.seal(preview),
            )
        )
    await db.flush()
    return batch


async def cancel_unused(db, batch):
    for item in await items(db, batch):
        if item.state not in ("unused", "bound"):
            continue
        link = await db.get(SkillCost, item.item_id)
        if link:
            hold = await db.get_one(Reservation, link.reservation_id, with_for_update=True)
            if hold.state != "reserved":
                continue
            await budget.release(db, hold)
            effect = await db.get_one(Effect, link.effect_id)
            effect.state = "canceled"
        item.state = "canceled"
    batch.state = "canceled"
    await db.flush()


async def opened(db, fence, actor):
    return await db.scalar(
        select(ImageBatch)
        .filter_by(**p.scope(fence), request_id=actor.request_id, path_id=actor.path_id)
        .where(ImageBatch.state.in_(("prepared", "approved")))
        .order_by(ImageBatch.created_at)
        .with_for_update()
    )


async def prepared_offer(db, fence, subject: UUID):
    p.require(
        subject == fence.tenant.user_id
        and settings.skill_policy_mode == "enforce"
        and fence.skill_policy_mode == "enforce"
        and settings.skill_image_consent
    )
    actor, _, _ = await p.authorize(db, fence, "prepare")
    await p.check_company_access(db, fence)
    batch = await opened(db, fence, actor)
    p.require(batch and batch.state == "prepared" and utc(batch.expires_at) > datetime.now(UTC))
    group = await items(db, batch)
    p.require(len(group) == 2 and all(i.state == "unused" for i in group))
    service = await provider(db, fence, agent_id=actor.actor_agent_id)
    quote = {
        "preview_version": 1,
        "batch_id": str(batch.batch_id),
        "items": [i.fingerprint for i in group],
        "max_total": format(batch.maximum, ".8f"),
        "provider": service.name,
        "model": service.model,
    }
    cost = await preview(db, quote, batch.expires_at, service=service)
    return batch, consent_digest(batch, group), cost


async def preauthorize(db, fence, batch_id: UUID, subject: UUID, expected_digest: str):
    """Consume an authenticated user's exact prior choice. Never exposed as a model tool."""
    batch, bound, _ = await prepared_offer(db, fence, subject)
    p.require(batch.batch_id == batch_id and bound == expected_digest)
    batch.consent = expected_digest
    batch.state = "approved"
    await db.flush()


def consent_digest(batch, group):
    return digest(
        [
            str(batch.batch_id),
            str(batch.user_id),
            str(batch.request_id),
            str(batch.path_id),
            [i.fingerprint for i in group],
            format(batch.maximum, ".8f"),
            batch.currency,
            utc(batch.expires_at).isoformat(),
        ]
    )


async def bind_item(db, fence, actor, price, expiry, separate):
    batch = await opened(db, fence, actor)
    if batch:
        unused = next((i for i in await items(db, batch) if i.state == "unused"), None)
        if (
            separate
            or utc(batch.expires_at) <= datetime.now(UTC)
            or not unused
            or unused.fingerprint != digest(price.identity())
        ):
            await cancel_unused(db, batch)
            batch = None
    if not batch:
        batch = await create_batch(db, fence, actor, [price], expiry)
    group = await items(db, batch)
    item = next(i for i in group if i.state == "unused")
    item.state = "bound"
    ask = batch.state != "approved"
    if ask:
        batch.state = "waiting"
    s = price.service
    quote = {
        "preview_version": 1,
        "batch_id": str(batch.batch_id),
        "item_id": str(item.item_id),
        "items": [i.fingerprint for i in group],
        "model": price.request["model"],
        "provider": s.name,
        "max_total": format(batch.maximum, ".8f"),
    }
    return quote, min(expiry, utc(batch.expires_at)), ask


async def preview(db, quote, expiry, *, service: Provider | None = None):
    if "preview_version" in quote:
        version = quote["preview_version"]
        p.require(type(version) is int and version == 1, "plan_changed")
    batch = await db.get_one(ImageBatch, UUID(quote["batch_id"]))
    group = await items(db, batch)
    p.require(
        quote["items"] == [i.fingerprint for i in group]
        and quote["max_total"] == format(batch.maximum, ".8f")
        and batch.maximum == sum(i.maximum for i in group)
    )
    details = []
    for item in group:
        try:
            detail = skill_image_preview.unseal(item)
        except (cipher.CipherError, TypeError, ValueError) as exc:
            raise ContractError("plan_changed") from exc
        p.require(isinstance(detail, dict))
        binding = detail.pop("binding", None)
        offer = detail.pop("offer", None)
        if service is not None:
            p.require(offer == _offer_key(service), "quote_expired")
        p.require(
            (
                binding == [str(batch.batch_id), item.position, item.fingerprint]
                or (binding is None and "preview_version" not in quote)
            )
            and detail.get("provider") == quote["provider"]
            and detail.get("model") == quote["model"]
            and detail.get("max") == format(item.maximum, ".8f")
            and isinstance(detail.get("summary"), str)
            and detail["summary"]
            and isinstance(detail.get("reference_files"), list),
            "plan_changed",
        )
        details.append(detail)
    return {
        "provider": quote["provider"],
        "model": quote["model"],
        "items": details,
        "currency": "USD",
        "max_total": quote["max_total"],
        "expires_at": utc(expiry).isoformat(),
        "allow_session": False,
        "reference_files": [n for i in details for n in i["reference_files"]],
    }


async def consent(db, plan):
    quote = plan.plan["quote"]
    batch = await db.get_one(ImageBatch, UUID(quote["batch_id"]), with_for_update=True)
    p.require(
        batch.state == "waiting"
        and batch.request_id == plan.request_id
        and batch.path_id == plan.path_id
    )
    if plan.state == "approved":
        batch.state = "approved"
        batch.consent = plan.plan_digest
    else:
        await cancel_unused(db, batch)


async def reserve_and_claim(db, fence, actor, plan, price, pins):
    from app.services.execution_contract.effects import _authorize_claim

    authorized = await _authorize_claim(db, fence, pins, None)
    p.require(actor.participant_id == authorized.participant_id)
    return await _reserve_authorized(db, fence, authorized, plan, price, pins)


async def _reserve_authorized(db, fence, actor, plan, price, pins):
    from app.services.execution_contract.effects import _claim_locked

    p.require(
        actor.run_id == fence.run_id and actor.credential_subject_user_id == fence.tenant.user_id
    )

    s = price.service
    await ensure_available(db, s)
    quote = plan.plan["quote"]
    batch = await db.get_one(ImageBatch, UUID(quote["batch_id"]), with_for_update=True)
    group = await items(db, batch)
    item = next(i for i in group if i.item_id == UUID(quote["item_id"]))
    p.require(
        batch.state == "approved"
        and batch.consent
        and item.state == "bound"
        and item.plan_id == plan.plan_id
        and actor.request_id == batch.request_id
        and actor.path_id == batch.path_id
        and utc(batch.expires_at) > datetime.now(UTC)
        and item.fingerprint == digest(price.identity())
        and quote["items"] == [i.fingerprint for i in group]
        and batch.maximum == sum(i.maximum for i in group)
        and item.maximum == s.maximum
    )
    org = {"tenant_id": actor.tenant_id, "org_id": actor.org_id}
    if item.position == 0:
        bundle = []
        for part in group:
            effect = await plan_effect(
                db,
                actor,
                Intent(
                    plan.call_id,
                    "image:" + str(batch.batch_id),
                    "paid",
                    part.fingerprint,
                    batch.consent,
                    "key",
                    str(part.item_id),
                ),
            )
            rates = budget.Quote(
                part.maximum, s.rate, s.name, quote_id=part.item_id, expires=utc(batch.expires_at)
            )
            limits = (
                budget.Lifetime("bundle", batch.batch_id, utc(batch.created_at), batch.maximum),
                budget.Lifetime("item", part.item_id, utc(batch.created_at), part.maximum),
            )
            bundle.append((effect, rates, limits))
        holds = await budget.reserve_bundle(db, bundle)
        for part, hold in zip(group, holds, strict=True):
            db.add(
                SkillCost(
                    **org,
                    item_id=part.item_id,
                    effect_id=hold.effect_id,
                    reservation_id=hold.reservation_id,
                    provider=digest([s.name, s.account]),
                    transport_started=False,
                )
            )
        await db.flush()
    link = await db.get_one(SkillCost, item.item_id)
    paid = replace(pins, approved_digest=batch.consent, plan_digest=batch.consent)
    result = await _claim_locked(db, actor, link.effect_id, fence, batch.consent, paid, None, True)
    p.require(result.send and result.provider_ref)
    item.state = "sent"
    if not any(i.state == "unused" for i in group):
        batch.state = "closed"
    return item.item_id, result


def valid_receipt(receipt: object) -> bool:
    if not (
        isinstance(receipt, Receipt)
        and isinstance(receipt.ref, str)
        and receipt.ref.strip()
        and isinstance(receipt.amount, Decimal)
        and type(receipt.day) is date
        and isinstance(receipt.data, bytes)
    ):
        return False
    try:
        budget.money(receipt.amount)
    except ContractError:
        return False
    return True


async def settle(db, item_id, attempt_id, receipt):
    link = await db.get_one(SkillCost, item_id, with_for_update=True, populate_existing=True)

    attempt = await db.get_one(Attempt, attempt_id, populate_existing=True)
    p.require(attempt.effect_id == link.effect_id and attempt.outcome != "canceled")
    if receipt is None:
        return await reconcile(db, attempt_id, Evidence("unknown", ""))
    p.require(valid_receipt(receipt), "provider_unknown")
    content = hashlib.sha256(receipt.data).hexdigest() if receipt.data else None
    ref = digest([link.provider, receipt.ref])
    p.require(link.receipt in (None, ref) and link.image_sha256 in (None, content))
    await db.flush()
    try:
        async with db.begin_nested():
            link.receipt = ref
            link.image_sha256 = content
            await db.flush([link])
    except IntegrityError as exc:
        if (
            getattr(exc.orig, "sqlstate", None) != "23505"
            and getattr(exc.orig, "sqlite_errorname", None) != "SQLITE_CONSTRAINT_UNIQUE"
        ):
            raise
        return await reconcile(db, attempt_id, Evidence("unknown", ""))
    line = Line(uuid5(item_id, ref), receipt.amount, receipt.day, source=ref, account=link.provider)
    return await reconcile(db, attempt_id, Evidence("charged", ref), (line,))


async def recover_receipt(db, item_id, attempt_id, service: Provider):
    """Use a dedicated reconciliation session. A missing receipt never authorizes a retry."""

    link = await db.get_one(SkillCost, item_id)
    attempt = await db.get_one(Attempt, attempt_id)
    p.require(
        link.provider == digest([service.name, service.account])
        and attempt.effect_id == link.effect_id
    )
    effect = await db.get_one(Effect, link.effect_id)
    key = effect.provider_ref
    scope = (link.tenant_id, link.org_id)
    p.require(key)
    await db.commit()
    receipt = await service.lookup(key)
    if not valid_receipt(receipt):
        return None
    from app.authz.execution_mode import bind_org

    await bind_org(db, *scope)
    result = await settle(db, item_id, attempt_id, receipt)
    await db.commit()
    return None if result.accounting_state == "unknown" else result


async def payment_for_recovery(db, fence, plan, price):
    from app.services.execution_contract.effects import Claim

    item_id = UUID(plan.plan["quote"]["item_id"])
    item = await db.get_one(ImageItem, item_id)
    link = await db.get_one(SkillCost, item_id)
    effect = await db.get_one(Effect, link.effect_id)
    attempt = await db.scalar(
        select(Attempt).filter_by(
            effect_id=effect.effect_id,
            run_id=fence.run_id,
            owner_generation=fence.generation,
            request_id=plan.request_id,
            path_id=plan.path_id,
        )
    )
    p.require(
        attempt
        and item.plan_id == plan.plan_id
        and item.state == "sent"
        and item.fingerprint == digest(price.identity())
        and (
            link.transport_started
            or (
                attempt.attempt_no > 1
                and not attempt.ended_at
                and effect.state == "dispatching"
                and not link.receipt
                and not link.image_sha256
            )
        )
        and effect.provider_ref
        and effect.item_key == str(item_id)
        and effect.args_digest == item.fingerprint
        and effect.state in ("dispatching", "completed", "unknown")
        and link.provider == digest([price.service.name, price.service.account])
    )
    return item_id, Claim(attempt.attempt_id, not link.transport_started, effect.provider_ref)


async def begin_transport(db, fence, job):
    item_id, claim = job.payment
    price = job.target.image
    link = await db.get_one(SkillCost, item_id, with_for_update=True, populate_existing=True)
    attempt = await db.get_one(Attempt, claim.attempt_id)
    effect = await db.get_one(Effect, link.effect_id)
    item = await db.get_one(ImageItem, item_id)
    p.require(
        attempt.run_id == fence.run_id
        and (link.transport_started or not attempt.ended_at)
        and attempt.owner_generation == fence.generation
        and attempt.effect_id == effect.effect_id
        and effect.provider_ref == claim.provider_ref
        and claim.provider_ref
        and item.plan_id == job.plan_id
        and item.state == "sent"
        and link.provider == digest([price.service.name, price.service.account])
        and item.fingerprint == digest(price.identity())
    )
    if link.transport_started:
        return False
    p.require(
        claim.send and effect.state == "dispatching" and not attempt.ended_at and not link.receipt
    )
    await ensure_available(db, price.service)
    link.transport_started = True
    return True


async def relay(fence, job, root):
    from app.skills.execution.skill_dispatch import recheck, recheck_locked

    price = job.target.image
    item_id, claim = job.payment
    async with open_run_session(fence) as db:
        await recheck_locked(db, fence, job)
        send = await begin_transport(db, fence, job)
        await db.commit()
    try:
        receipt = (
            await price.service.send(claim.provider_ref, price.request, price.references)
            if send
            else await price.service.lookup(claim.provider_ref)
        )
    except Exception:
        receipt = None
    if not valid_receipt(receipt):
        receipt = None
    async with open_run_session(fence) as db:
        result = await settle(db, item_id, claim.attempt_id, receipt)
        await db.commit()
    if not receipt or result.accounting_state == "unknown":
        raise ContractError("provider_unknown")
    p.require(receipt.amount <= price.service.maximum, "provider_suspended")
    await recheck()
    try:
        return save(root, item_id, receipt.data)
    except (ValueError, OSError, ContractError, Image.DecompressionBombError) as exc:
        raise ContractError("save_pending") from exc


def save(root, item_id, data):
    p.require(0 < len(data) <= 20 * 1024**2)
    with Image.open(io.BytesIO(data), formats=["PNG", "JPEG", "WEBP"]) as im:
        p.require(im.width * im.height <= 20000000)
        ext = {"PNG": "png", "JPEG": "jpg", "WEBP": "webp"}[im.format or ""]
        im.verify()
    path = root / f"image-{item_id.hex}.{ext}"
    try:
        with path.open("xb") as stream:
            stream.write(data)
    except FileExistsError:
        p.require(not path.is_symlink() and path.read_bytes() == data)
    return path.name


class BatchInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    items: list[Picture] = Field(min_length=2, max_length=2)


def batch_tool(ctx):
    @tool(args_schema=BatchInput)
    async def prepare_image_batch(items: list[Picture]) -> dict:
        """사진 두 장의 내용과 비용을 미리 확인합니다. 예약이나 전송은 하지 않습니다."""
        fence = current_run_fence()
        if not fence or not ctx or ctx.requires_sandbox:
            raise ContractError("scope_changed")
        p.require(
            fence.skill_policy_mode == "enforce"
            and ctx.goal_sandbox_run_id == str(fence.run_id)
            and ctx.thread_id == str(fence.conversation_id)
            and len(items) == 2
            and settings.skill_policy_mode == "enforce"
            and settings.skill_image_consent
        )
        async with open_run_session(fence) as db:
            actor, req, _ = await p.authorize(db, fence, "prepare")
            prices = []
            expiry = min(utc(req.deadline), datetime.now(UTC) + timedelta(minutes=15))
            for picture in items:
                import shlex

                cmd = [
                    "python",
                    "scripts/generate_image.py",
                    "--prompt",
                    picture.prompt,
                    "--model",
                    picture.model,
                    "--aspect-ratio",
                    picture.aspect_ratio,
                    "--image-size",
                    picture.image_size,
                ]
                for ref in picture.references:
                    cmd.extend(["--reference", ref.filename])
                target = await p.resolve(
                    db,
                    fence,
                    actor,
                    "execute_in_skill",
                    {
                        "skill_directory": f"/runtime/{ctx.thread_id}/skills/image-generation/",
                        "command": shlex.join(cmd),
                    },
                    ctx,
                )
                price = target.image
                if not isinstance(price, Price) or not target.expires:
                    raise ContractError("scope_changed")
                p.require(
                    price
                    and [str(ref.version_id) for ref in picture.references]
                    == [r[1] for r in price.request["references"]]
                )
                prices.append(price)
                expiry = min(expiry, utc(target.expires))
            prior = await opened(db, fence, actor)
            if prior:
                await cancel_unused(db, prior)
            batch = await create_batch(db, fence, actor, prices, expiry)
            result = {
                "state": "prepared",
                "batch_id": str(batch.batch_id),
                "count": 2,
                "provider": prices[0].service.name,
                "model": prices[0].request["model"],
                "currency": "USD",
                "max_total": format(batch.maximum, ".8f"),
                "expires_at": batch.expires_at.isoformat(),
            }
            await db.commit()
            return result

    return prepare_image_batch
