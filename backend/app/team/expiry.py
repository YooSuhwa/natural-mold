"""Find due identifiers across organizations and settle each in its original scope."""

import logging
from collections.abc import Callable

from sqlalchemy import and_, or_, select
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession

from app.authz.org_context import OrgContext
from app.database import platform_session, tenant_session
from app.models.team import Message, Team
from app.team.access import clock, owner
from app.team.lifecycle import settle

logger = logging.getLogger(__name__)


async def expire_due(maker: Callable[[], AsyncSession]) -> int:
    async with platform_session("scheduler.run_sweep", maker=maker) as db:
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
    for team_id, tenant, org, user in items:
        ctx = OrgContext(tenant_id=tenant, org_id=org, user_id=user)
        try:
            async with tenant_session(ctx, maker=maker) as db:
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
