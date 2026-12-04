"""Continue durable room commands once a stopped run or a feature hold clears."""

import logging
from datetime import UTC, datetime, timedelta

from sqlalchemy import select, update

from app.authz.org_context import OrgContext
from app.database import platform_session, tenant_session
from app.models.room_work_command import RoomWorkCommand
from app.services.room_work_commands import advance_room_work_command

logger = logging.getLogger(__name__)
_RECOVERABLE = ("stopping", "held", "ready")
_RETRY_DELAY = timedelta(seconds=5)


async def recover_room_commands(*, limit: int = 32) -> int:
    """Attempt a bounded batch, oldest check first. Return the number claimed."""
    if limit <= 0:
        return 0
    cutoff = datetime.now(UTC)
    due = (
        RoomWorkCommand.status.in_(_RECOVERABLE),
        RoomWorkCommand.next_check_at <= cutoff,
    )
    async with platform_session("rooms.command_recovery") as scan:
        candidates = (
            await scan.execute(
                select(
                    RoomWorkCommand.id,
                    RoomWorkCommand.tenant_id,
                    RoomWorkCommand.org_id,
                    RoomWorkCommand.actor_user_id,
                )
                .where(*due)
                .order_by(RoomWorkCommand.next_check_at, RoomWorkCommand.id)
                .limit(limit)
            )
        ).all()

    attempted = 0
    for command_id, tenant_id, org_id, actor_id in candidates:
        context = OrgContext(tenant_id=tenant_id, org_id=org_id, user_id=actor_id)
        try:
            async with tenant_session(context) as db:
                # Commit the retry time before taking the domain locks. A lost worker
                # or an authorization outage leaves every other due command eligible.
                claimed = await db.scalar(
                    update(RoomWorkCommand)
                    .where(
                        RoomWorkCommand.id == command_id,
                        RoomWorkCommand.tenant_id == tenant_id,
                        RoomWorkCommand.org_id == org_id,
                        RoomWorkCommand.actor_user_id == actor_id,
                        *due,
                    )
                    .values(next_check_at=datetime.now(UTC) + _RETRY_DELAY)
                    .returning(RoomWorkCommand.id)
                )
                await db.commit()
                if claimed is None:
                    continue
                attempted += 1
                await advance_room_work_command(db, command_id)
                await db.commit()
        except Exception as error:
            logger.warning(
                "Room command recovery deferred command=%s error=%s",
                command_id,
                type(error).__name__,
            )
    return attempted
