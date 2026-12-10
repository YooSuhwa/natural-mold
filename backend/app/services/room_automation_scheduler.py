"""Admit due Room occurrences under their original owner's live grant."""

import logging
from datetime import UTC, datetime
from uuid import UUID

from sqlalchemy import select, tuple_, update

from app.authz.conversation_agent_checks import current_authz
from app.authz.org_context import OrgContext
from app.database import platform_session, tenant_session
from app.exceptions import AppError
from app.models.room_automation import RoomAutomation
from app.services.room_automations import fire

logger = logging.getLogger(__name__)
_cursor: tuple[datetime, UUID] | None = None


async def recover_room_schedules() -> None:
    global _cursor
    row = RoomAutomation
    query = select(row.id, row.org_id, row.tenant_id, row.user_id, row.next_fire_at).where(
        row.kind == "schedule", row.status == "active", row.next_fire_at <= datetime.now(UTC)
    )
    if _cursor:
        query = query.where(tuple_(row.next_fire_at, row.id) > _cursor)
    async with platform_session("rooms.due_schedules") as scan:
        due = (await scan.execute(query.order_by(row.next_fire_at, row.id).limit(16))).all()
    _cursor = (due[-1].next_fire_at, due[-1].id) if len(due) == 16 else None
    for item in due:
        owner = OrgContext(org_id=item.org_id, tenant_id=item.tenant_id, user_id=item.user_id)
        try:
            async with tenant_session(owner) as db:
                scheduled = (
                    item.next_fire_at.replace(tzinfo=UTC)
                    if item.next_fire_at.tzinfo is None
                    else item.next_fire_at.astimezone(UTC)
                )
                await fire(
                    db, owner, item.id, scheduled.isoformat(), current_authz(), scheduled=scheduled
                )
                await db.commit()
        except AppError as exc:
            if exc.status in (403, 404) or exc.code == "ROOM_AUTOMATION_GRANT_CHANGED":
                async with tenant_session(owner) as db:
                    await db.execute(
                        update(row)
                        .where(
                            row.id == item.id,
                            row.org_id == owner.org_id,
                            row.tenant_id == owner.tenant_id,
                            row.user_id == owner.user_id,
                            row.status == "active",
                            row.next_fire_at == item.next_fire_at,
                        )
                        .values(status="paused", next_fire_at=None)
                    )
                    await db.commit()
            else:
                logger.warning("Room schedule %s deferred (%s)", item.id, exc.code)
        except Exception as exc:
            logger.warning("Room schedule %s deferred (%s)", item.id, type(exc).__name__)
