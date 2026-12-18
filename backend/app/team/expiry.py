"""Find due identifiers across organizations and settle each in its original scope."""

import logging
from collections.abc import Callable

from sqlalchemy import and_, or_, select
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession

from app.authz.org_context import OrgContext
from app.models.team import Message, Team
from app.team.access import clock, owner
from app.team.lifecycle import settle

logger = logging.getLogger(__name__)
WAKE_BATCH = 100


async def expire_due(
    platform: Callable[[], AsyncSession], tenant: Callable[[OrgContext], AsyncSession]
) -> int:
    async with platform() as db:
        now = await clock(db)
        due = (
            select(Message.id)
            .where(
                Message.team_id == Team.id,
                Message.expires_at <= now,
                or_(
                    Message.decision.in_(("open", "user")),
                    and_(
                        Message.kind != "question",
                        Message.read_at.is_(None),
                        Message.state.in_(
                            (
                                "next",
                                "hold",
                                "resume",
                                "start",
                                "reserved",
                                "dispatched",
                                "inflight",
                            )
                        ),
                    ),
                ),
            )
            .exists()
        )
        items = (
            await db.execute(
                select(Team.id, Team.tenant_id, Team.org_id, Team.user_id)
                .where(Team.closed.is_(False), or_(Team.closes_at <= now, due))
                .order_by(Team.closes_at, Team.id)
                .limit(100)
            )
        ).all()
    count = 0
    for team_id, tid, org, user in items:
        ctx = OrgContext(tenant_id=tid, org_id=org, user_id=user)
        try:
            async with tenant(ctx) as db:
                team = await db.scalar(
                    select(Team)
                    .filter_by(**owner(ctx), id=team_id, closed=False)
                    .with_for_update(skip_locked=True)
                )
                if team:
                    await settle(db, team)
                    await db.commit()
                    count += 1
        except SQLAlchemyError as exc:
            logger.warning("Team expiry deferred (%s)", type(exc).__name__)
    return count


async def wake_replies(
    platform: Callable[[], AsyncSession], tenant: Callable[[OrgContext], AsyncSession]
) -> int:
    from app.config import settings
    from app.models.team import Task
    from app.team.wakeup import try_queue

    if not settings.team_messaging_enabled or not settings.inbox_agent_sources_enabled:
        return 0
    count = 0
    cursor = None
    start = None
    while True:
        async with platform() as db:
            start = start or await clock(db)
            query = (
                select(Message.id, Message.expires_at, Team.tenant_id, Team.org_id, Team.user_id)
                .join(Team, Team.id == Message.team_id)
                .join(Task, Task.id == Message.recipient_id)
                .where(
                    Team.closed.is_(False),
                    or_(
                        and_(
                            Task.mode == "independent",
                            Task.state == "waiting",
                            Task.interrupt.is_not(None),
                            Task.waiting_for == Message.question_id,
                            Message.state.in_(("resume", "hold")),
                        ),
                        and_(
                            Task.mode == "root",
                            Task.state == "idle",
                            Message.kind == "question",
                            Message.decision == "open",
                            Message.state.in_(("start", "hold")),
                        ),
                    ),
                    Message.read_at.is_(None),
                    Message.expires_at > start,
                    Message.created_at <= start,
                )
            )
            if cursor:
                expires, last = cursor
                query = query.where(
                    or_(
                        Message.expires_at > expires,
                        and_(Message.expires_at == expires, Message.id > last),
                    )
                )
            items = (
                await db.execute(query.order_by(Message.expires_at, Message.id).limit(WAKE_BATCH))
            ).all()
        for mid, _, tid, org, user in items:
            ctx = OrgContext(tenant_id=tid, org_id=org, user_id=user)
            async with tenant(ctx) as db:
                if await try_queue(db, ctx, mid):
                    count += 1
        if len(items) < WAKE_BATCH:
            return count
        cursor = items[-1].expires_at, items[-1].id
