"""Operator lookup by tenant, organization and image item. No execution or publication."""

import argparse
import asyncio
import os
import socket
from uuid import NAMESPACE_URL, UUID, uuid5

from sqlalchemy import select

from app.authz.execution_mode import bind_org
from app.database import SessionTenant, tenant_session
from app.models.execution_contract import Attempt, Effect
from app.models.skill_execution import ImageItem, SkillCost
from app.services.execution_contract.identity import ContractError, Scope
from app.services.execution_contract.settlement import Evidence, reconcile
from app.services.image_model_connection import RegisteredImage
from app.skills.execution import skill_images as images
from app.skills.execution.execution_plans import require
from app.skills.execution.skill_adapters.apimaster import APIMaster


async def _confirm_unsent(db, link, effect, attempt, service: APIMaster | RegisteredImage):
    key = effect.provider_ref
    require(key)
    scope = link.tenant_id, link.org_id
    item_id, attempt_id = link.item_id, attempt.attempt_id
    await db.commit()
    proof = await service.rejection(key)
    if not proof:
        return False
    await bind_org(db, *scope)
    link = await db.get_one(SkillCost, item_id, with_for_update=True, populate_existing=True)
    item = await db.get_one(ImageItem, item_id, with_for_update=True, populate_existing=True)
    effect = await db.get_one(Effect, link.effect_id, populate_existing=True)
    require(
        link.transport_started
        and not link.receipt
        and not link.image_sha256
        and effect.state == "unknown"
        and item.state == "sent"
        and effect.args_digest == item.fingerprint
        and effect.provider_ref == key
    )
    operator = uuid5(
        NAMESPACE_URL, f"urn:moldy:local-operator:{socket.gethostname()}:{os.geteuid()}"
    )
    result = await reconcile(
        db, attempt_id, Evidence("unsent", proof, operator, service.name + "_not_accepted")
    )
    require(result.accounting_state == "released")
    item.state = "canceled"
    await db.commit()
    return True


async def lookup_unknown(
    db, tenant_id: UUID, org_id: UUID, item_id: UUID, *, confirm_unsent=False
) -> bool:
    await bind_org(db, tenant_id, org_id)
    pair = (
        await db.execute(
            select(SkillCost, Effect)
            .join(Effect, Effect.effect_id == SkillCost.effect_id)
            .where(
                SkillCost.tenant_id == tenant_id,
                SkillCost.org_id == org_id,
                SkillCost.item_id == item_id,
                SkillCost.transport_started.is_(True),
                Effect.effect_kind == "paid",
                Effect.item_key == str(item_id),
            )
        )
    ).one_or_none()
    require(pair, "unknown_item")
    link, effect = pair
    if confirm_unsent and effect.state == "canceled" and not link.receipt:
        return True
    if not confirm_unsent and link.receipt and effect.state == "completed":
        return True
    require(effect.state == "unknown" and not link.receipt, "not_unknown")
    attempt = (
        await db.scalars(select(Attempt).filter_by(effect_id=link.effect_id, outcome="unknown"))
    ).one()
    service = await images.provider_for(db, Scope(tenant_id, org_id), recovery=(link, attempt))
    if not service:
        raise ContractError("provider_unavailable")
    if confirm_unsent:
        if not isinstance(service, (APIMaster, RegisteredImage)):
            raise ContractError("provider_unavailable")
        return await _confirm_unsent(db, link, effect, attempt, service)
    return await images.recover_receipt(db, item_id, attempt.attempt_id, service) is not None


async def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for field in ("tenant", "org", "item"):
        parser.add_argument(field, type=UUID)
    parser.add_argument(
        "--confirm-unsent",
        action="store_true",
        help="Release only a proven final pre-generation rejection with zero charge.",
    )
    args = parser.parse_args()
    async with tenant_session(SessionTenant(args.tenant)) as db:
        try:
            confirmed = await lookup_unknown(
                db, args.tenant, args.org, args.item, confirm_unsent=args.confirm_unsent
            )
        except Exception:
            raise SystemExit("Receipt lookup failed. Check the scope and provider.") from None
        if not confirmed:
            raise SystemExit("Receipt still unconfirmed.")
        print(
            "Submission rejected without charge." if args.confirm_unsent else "Receipt confirmed."
        )


if __name__ == "__main__":
    asyncio.run(main())
