"""Route one private work ID per tenant without exposing instructions to the scheduler."""

from uuid import UUID

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.authz.org_context import OrgContext
from app.models.independent_chat_job import IndependentChatJob as Job
from app.models.moldy import MoldyStep, MoldyWork

WAITING = ("waiting_serial", "waiting_capacity")


async def next_turns(db: AsyncSession, after: UUID | None = None) -> list[tuple[OrgContext, UUID]]:
    last = (
        select(Job.tenant_id, Job.user_id, func.max(Job.created_at).label("assigned"))
        .join(MoldyStep, MoldyStep.independent_job_id == Job.id)
        .join(MoldyWork, MoldyWork.id == MoldyStep.work_id)
        .where(MoldyWork.operation == "task.start")
        .group_by(Job.tenant_id, Job.user_id)
        .subquery()
    )
    waiting = (
        select(
            MoldyWork.id,
            MoldyWork.org_id,
            MoldyWork.tenant_id,
            MoldyWork.user_id,
            func.row_number()
            .over(
                partition_by=MoldyWork.tenant_id,
                order_by=(last.c.assigned.asc().nulls_first(), MoldyWork.created_at, MoldyWork.id),
            )
            .label("rank"),
        )
        .outerjoin(
            last, (last.c.tenant_id == MoldyWork.tenant_id) & (last.c.user_id == MoldyWork.user_id)
        )
        .where(
            MoldyWork.execution_mode.in_(("self", "delegated")),
            MoldyWork.operation == "task.start",
            MoldyWork.state.in_(WAITING),
        )
    )
    if after:
        waiting = waiting.where(MoldyWork.tenant_id > after)
    ranked = waiting.subquery()
    rows = await db.execute(
        select(ranked).where(ranked.c.rank == 1).order_by(ranked.c.tenant_id).limit(32)
    )
    return [(OrgContext(row.org_id, row.tenant_id, row.user_id), row.id) for row in rows]
