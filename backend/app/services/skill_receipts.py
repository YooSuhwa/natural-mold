"""Operator lookup by tenant, organization and image item. No execution or publication."""

import argparse
import asyncio
from uuid import UUID

from sqlalchemy import select

from app.agent_runtime import skill_images as images
from app.agent_runtime.execution_plans import require
from app.authz.execution_mode import bind_org
from app.database import SessionTenant, tenant_session
from app.models.execution_contract import Attempt, Effect
from app.models.skill_execution import SkillCost
from app.services.execution_contract.identity import ContractError, Scope


async def lookup_unknown(db, tenant_id: UUID, org_id: UUID, item_id: UUID) -> bool:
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
    if link.receipt and effect.state == "completed":
        return True
    require(effect.state == "unknown" and not link.receipt, "not_unknown")
    attempt = (
        await db.scalars(select(Attempt).filter_by(effect_id=link.effect_id, outcome="unknown"))
    ).one()
    service = images.provider_for(Scope(tenant_id, org_id))
    if not service:
        raise ContractError("provider_unavailable")
    return await images.recover_receipt(db, item_id, attempt.attempt_id, service) is not None


async def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for field in ("tenant", "org", "item"):
        parser.add_argument(field, type=UUID)
    args = parser.parse_args()
    async with tenant_session(SessionTenant(args.tenant)) as db:
        try:
            confirmed = await lookup_unknown(db, args.tenant, args.org, args.item)
        except Exception:
            raise SystemExit("Receipt lookup failed. Check the scope and provider.") from None
        if not confirmed:
            raise SystemExit("Receipt still unconfirmed.")
        print("Receipt confirmed.")


if __name__ == "__main__":
    asyncio.run(main())
