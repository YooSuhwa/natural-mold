"""Request terminal and retention hooks under the common request lock."""

import logging
import shutil
from pathlib import Path
from uuid import UUID

from sqlalchemy import delete, event, select, update
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import Session, SessionTransaction

from app.config import settings
from app.models.skill_execution import ImageBatch, ImageItem, SkillAction, SkillPlan, SkillPlanRun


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
