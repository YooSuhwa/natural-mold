"""Schedule the tool connection wait check job (2-5): companies with due or cleanable
waits, the company's cleanup, then each claimed wait in its user's company session."""

import logging
from uuid import UUID

from apscheduler.triggers.interval import IntervalTrigger
from sqlalchemy import and_, or_, select

from app.database import SessionTenant, async_session, platform_session, tenant_session
from app.scheduler import _leader_job_runner, get_scheduler, scheduler_leader_is_healthy
from app.scheduler_job_ids import LeaderSchedulerJobId

logger = logging.getLogger(__name__)
_TENANTS_PER_TICK = 16
_last_tenant: UUID | None = None


async def _due_tenant_ids(after: UUID | None) -> list[UUID]:
    from app.models.conversation_run import utc_now_naive
    from app.models.tool_connection_wait import ToolConnectionWait as Wait
    from app.services.tool_connection_wait_cleanup import cleanup_due
    from app.services.tool_connection_wait_worker import DUE

    now = utc_now_naive()
    async with platform_session("scheduler.tool_connection_waits", maker=async_session) as db:
        query = (
            select(Wait.tenant_id)
            .where(
                or_(
                    and_(
                        Wait.status.in_(DUE),
                        Wait.available_at <= now,
                        or_(Wait.lease_until.is_(None), Wait.lease_until < now),
                    ),
                    cleanup_due(now, db.get_bind().dialect.name),
                )
            )
            .group_by(Wait.tenant_id)
        )
        if after is not None:
            query = query.order_by(Wait.tenant_id <= after)
        return list(await db.scalars(query.order_by(Wait.tenant_id).limit(_TENANTS_PER_TICK)))


async def check_due_tool_connection_waits() -> None:
    from app.services.tool_connection_wait_cleanup import clean_up_waits
    from app.services.tool_connection_wait_worker import claim_due_waits, process_claimed_wait

    global _last_tenant
    for tenant_id in await _due_tenant_ids(_last_tenant):
        if not await scheduler_leader_is_healthy():
            return
        _last_tenant = tenant_id
        try:
            await clean_up_waits(tenant_id)
        except Exception as error:
            logger.warning(
                "tool connection wait cleanup failed tenant=%s error_type=%s",
                tenant_id,
                type(error).__name__,
            )
        try:
            async with tenant_session(SessionTenant(tenant_id), maker=async_session) as db:
                claimed = await claim_due_waits(db, tenant_id)
        except Exception as error:
            logger.warning(
                "tool connection wait claim failed tenant=%s error_type=%s",
                tenant_id,
                type(error).__name__,
            )
            continue
        for wait in claimed:
            if not await scheduler_leader_is_healthy():
                return
            try:
                await process_claimed_wait(wait)
            except Exception as error:
                logger.warning(
                    "tool connection wait check failed tenant=%s id=%s error_type=%s",
                    tenant_id,
                    wait.id,
                    type(error).__name__,
                )


def register_tool_connection_wait_job() -> None:
    scheduler = get_scheduler()
    if scheduler.running:
        job_id = LeaderSchedulerJobId.TOOL_CONNECTION_WAIT_CHECK
        scheduler.add_job(
            _leader_job_runner(),
            IntervalTrigger(seconds=5),
            id=job_id,
            args=[job_id],
            replace_existing=True,
            coalesce=True,
            max_instances=1,
        )
