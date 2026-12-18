"""Request terminal and retention hooks under the common request lock."""

import logging
import shutil
from pathlib import Path
from uuid import UUID

from sqlalchemy import delete, event, select, update
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import Session, SessionTransaction

from app.config import settings
from app.models.execution_contract import Effect, Reservation
from app.models.skill_execution import (
    ImageBatch,
    ImageItem,
    SkillAction,
    SkillCost,
    SkillPlan,
    SkillPlanRun,
)
from app.services.execution_contract.budget import release


def review_directory(request_id: UUID) -> Path:
    return Path(settings.data_root) / "skill-reviews" / request_id.hex


_PENDING = "skill_review_cleanup"


def _after_commit(session: Session) -> None:
    transaction = session.get_nested_transaction() or session.get_transaction()
    actions = session.info.get(_PENDING, {})
    if not transaction or transaction not in actions:
        return
    paths = actions.pop(transaction)
    if transaction.parent is not None:
        actions.setdefault(transaction.parent, set()).update(paths)
        return
    for path in paths:
        try:
            shutil.rmtree(path)
        except FileNotFoundError:
            continue
        except OSError:
            logging.getLogger(__name__).warning("Failed to remove a private skill review")


def _ended(session: Session, txn: SessionTransaction) -> None:
    session.info.get(_PENDING, {}).pop(txn, None)


def clear_after_commit(db: AsyncSession, request_id: UUID):
    session = db.sync_session
    if _PENDING not in session.info:
        session.info[_PENDING] = {}
        event.listen(session, "after_commit", _after_commit)
        event.listen(session, "after_transaction_end", _ended)
    txn = session.get_nested_transaction() or session.get_transaction()
    if txn is not None:
        session.info[_PENDING].setdefault(txn, set()).add(review_directory(request_id))


async def release_unstarted_image(db: AsyncSession, effect: Effect, hold: Reservation) -> bool:
    """Only the server's durable transport marker can prove that a claim never left."""
    pair = (
        await db.execute(
            select(SkillCost, ImageItem)
            .join(ImageItem, ImageItem.item_id == SkillCost.item_id)
            .where(
                SkillCost.tenant_id == effect.tenant_id,
                SkillCost.org_id == effect.org_id,
                SkillCost.effect_id == effect.effect_id,
                SkillCost.reservation_id == hold.reservation_id,
                SkillCost.transport_started.is_(False),
                SkillCost.receipt.is_(None),
                SkillCost.image_sha256.is_(None),
                ImageItem.state == "sent",
                ImageItem.fingerprint == effect.args_digest,
            )
            .with_for_update()
            .execution_options(populate_existing=True)
        )
    ).one_or_none()
    if not pair or effect.item_key != str(pair[1].item_id):
        return False
    _, item = pair
    await release(db, hold, unsent_proof=f"image:{item.item_id}:transport_not_started")
    item.state = "canceled"
    return True


async def cancel_pending(db: AsyncSession, request_id: UUID):
    await db.execute(
        update(SkillPlan)
        .where(SkillPlan.request_id == request_id, SkillPlan.state.in_(("waiting", "approved")))
        .values(state="canceled")
    )
    await db.execute(
        update(SkillPlan)
        .where(SkillPlan.request_id == request_id, SkillPlan.state == "dispatching")
        .values(state="unknown")
    )
    batches = select(ImageBatch.batch_id).where(ImageBatch.request_id == request_id)
    await db.execute(
        update(ImageItem)
        .where(ImageItem.batch_id.in_(batches), ImageItem.state.in_(("unused", "bound")))
        .values(state="canceled")
    )
    await db.execute(
        update(ImageBatch)
        .where(
            ImageBatch.request_id == request_id,
            ImageBatch.state.in_(("prepared", "approved", "waiting")),
        )
        .values(state="canceled")
    )
    clear_after_commit(db, request_id)


async def detach(db: AsyncSession, request_id: UUID):
    plans = select(SkillPlan.plan_id).where(SkillPlan.request_id == request_id)
    for model in (SkillAction, SkillPlanRun):
        await db.execute(delete(model).where(model.plan_id.in_(plans)))
    await db.execute(
        update(SkillPlan).where(SkillPlan.request_id == request_id).values(root_run_id=None)
    )
    batches = select(ImageBatch.batch_id).where(ImageBatch.request_id == request_id)
    await db.execute(update(ImageItem).where(ImageItem.batch_id.in_(batches)).values(preview=""))
    clear_after_commit(db, request_id)
