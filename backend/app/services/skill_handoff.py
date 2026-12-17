"""Recover an image only before the transport marker, under the locked physical run."""

from datetime import UTC, datetime

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import aliased

from app.authz.execution_access import utc
from app.config import settings
from app.models.conversation_run import ConversationRun
from app.models.conversation_run import ConversationRunToolReceipt as Receipt
from app.models.execution_contract import Attempt, Effect, Reservation
from app.models.skill_execution import ImageBatch, ImageItem, SkillCost, SkillPlan
from app.services.execution_contract.identity import Scope, digest


async def pending_images(db: AsyncSession, run: ConversationRun):
    if (
        run.execution_contract_version != 1
        or (run.metadata_json or {}).get("skill_policy_mode") != "enforce"
        or settings.skill_policy_mode != "enforce"
        or not settings.skill_image_consent
        or run.status != "running"
        or not run.is_active
    ):
        return {}
    payment = aliased(Attempt)
    paid = aliased(Effect)
    rows = await db.execute(
        select(Receipt, Attempt, payment, SkillPlan, ImageItem, paid)
        .select_from(Receipt)
        .join(
            Attempt,
            (Attempt.run_id == Receipt.run_id) & (Attempt.storage_id == Receipt.tool_call_id),
        )
        .join(Effect, Effect.effect_id == Attempt.effect_id)
        .join(
            SkillPlan,
            (SkillPlan.request_id == Effect.request_id)
            & (SkillPlan.path_id == Effect.path_id)
            & (SkillPlan.call_id == Effect.call_id)
            & (SkillPlan.slot == Effect.slot_key)
            & (SkillPlan.plan_digest == Effect.plan_digest),
        )
        .join(ImageItem, ImageItem.plan_id == SkillPlan.plan_id)
        .join(ImageBatch, ImageBatch.batch_id == ImageItem.batch_id)
        .join(SkillCost, SkillCost.item_id == ImageItem.item_id)
        .join(paid, paid.effect_id == SkillCost.effect_id)
        .join(Reservation, Reservation.reservation_id == SkillCost.reservation_id)
        .join(payment, payment.effect_id == paid.effect_id)
        .where(
            Receipt.run_id == run.id,
            Receipt.owner_generation == run.owner_generation,
            Receipt.status == "started",
            Receipt.tool_name == "execute_in_skill",
            Receipt.tool_call_id == Effect.call_id,
            Receipt.result_json.is_(None),
            Attempt.owner_generation == run.owner_generation,
            Attempt.ended_at.is_(None),
            Effect.state == "dispatching",
            Effect.effect_kind.in_(("tool", "destructive")),
            SkillPlan.tenant_id == run.tenant_id,
            SkillPlan.org_id == run.org_id,
            SkillPlan.user_id == run.user_id,
            SkillPlan.conversation_id == run.conversation_id,
            SkillPlan.state == "dispatching",
            ImageItem.state == "sent",
            SkillCost.transport_started.is_(False),
            SkillCost.receipt.is_(None),
            SkillCost.image_sha256.is_(None),
            Reservation.state == "dispatching",
            Attempt.outcome.is_(None),
            payment.outcome.is_(None),
            ImageBatch.consent == paid.plan_digest,
            ImageBatch.state.in_(("approved", "closed")),
            Reservation.effect_id == paid.effect_id,
            paid.idempotency_class == "key",
            paid.effect_kind == "paid",
            paid.state == "dispatching",
            paid.provider_ref.is_not(None),
            paid.args_digest == ImageItem.fingerprint,
            paid.request_id == Attempt.request_id,
            paid.path_id == Attempt.path_id,
            payment.run_id == run.id,
            payment.owner_generation == run.owner_generation,
            payment.ended_at.is_(None),
            payment.participant_id == Attempt.participant_id,
        )
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    result = {}
    for receipt, tool, charge, plan, item, effect in rows:
        quote = plan.plan.get("quote")
        if (
            quote
            and quote.get("item_id") == effect.item_key == str(item.item_id)
            and effect.provider_ref
            == digest([str(run.id), effect.call_id, effect.item_key, str(effect.effect_id)])
            and plan.plan_digest == digest(plan.plan)
            and utc(plan.expires_at) > datetime.now(UTC)
        ):
            result[receipt.tool_call_id] = (receipt, tool, charge)
    return result


async def transfer_images(db: AsyncSession, run: ConversationRun) -> None:
    """After checkpoint validation, rotate both attempts with the owner in one transaction."""
    claims = await pending_images(db, run)
    if not claims:
        return
    generation = run.owner_generation + 1
    successors = []
    for receipt, tool, payment in claims.values():
        receipt.owner_generation = generation
        for old in (tool, payment):
            old.ended_at = datetime.now(UTC)
            old.outcome = "canceled"
            successors.append(
                Attempt(
                    **Scope(old.tenant_id, old.org_id).columns(),
                    request_id=old.request_id,
                    path_id=old.path_id,
                    effect_id=old.effect_id,
                    participant_id=old.participant_id,
                    run_id=old.run_id,
                    storage_id=old.storage_id,
                    owner_generation=generation,
                    attempt_no=old.attempt_no + 1,
                )
            )
    await db.flush()
    db.add_all(successors)
    await db.flush()
