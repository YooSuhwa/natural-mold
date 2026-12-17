"""Request terminal and retention hooks under the common request lock."""

import asyncio
import contextlib
import shutil
from pathlib import Path
from uuid import UUID

from sqlalchemy import delete, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import settings
from app.models.skill_execution import ImageBatch, ImageItem, SkillAction, SkillPlan, SkillPlanRun


def review_directory(request_id: UUID) -> Path:
    return Path(settings.data_root) / "skill-reviews" / request_id.hex


async def clear_reviews(request_id: UUID):
    with contextlib.suppress(FileNotFoundError):
        await asyncio.to_thread(shutil.rmtree, review_directory(request_id))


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
    await clear_reviews(request_id)


async def detach(db: AsyncSession, request_id: UUID):
    await clear_reviews(request_id)
    plans = select(SkillPlan.plan_id).where(SkillPlan.request_id == request_id)
    for model in (SkillAction, SkillPlanRun):
        await db.execute(delete(model).where(model.plan_id.in_(plans)))
    await db.execute(
        update(SkillPlan).where(SkillPlan.request_id == request_id).values(root_run_id=None)
    )
    batches = select(ImageBatch.batch_id).where(ImageBatch.request_id == request_id)
    await db.execute(update(ImageItem).where(ImageItem.batch_id.in_(batches)).values(preview=""))
