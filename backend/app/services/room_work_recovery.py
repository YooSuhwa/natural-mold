"""Hand each free room-agent slot to its next durable assignment on the API leader."""

import logging
from uuid import UUID

from app.authz.org_context import OrgContext
from app.database import platform_session, tenant_session
from app.models.room_work import RoomAssignment, RoomRequest
from app.services.room_work import dispatch_room_assignment
from app.services.room_work_dispatch_denial import settle_queued_dispatch_denial
from app.services.room_work_queue import ready_room_assignment_ids

logger = logging.getLogger(__name__)
_BATCH_SIZE = 32
_scan_after: UUID | None = None


async def recover_waiting_room_assignments() -> None:
    """Discover routing IDs across companies and re-authorize each delivery independently."""
    global _scan_after  # noqa: PLW0603 - the API leader resumes its bounded scan here
    query = (
        ready_room_assignment_ids()
        .join(RoomRequest, RoomRequest.id == RoomAssignment.request_id)
        .add_columns(RoomAssignment.tenant_id, RoomAssignment.org_id, RoomRequest.requester_user_id)
        .order_by(RoomAssignment.id)
        .limit(_BATCH_SIZE)
    )
    if _scan_after is not None:
        query = query.where(RoomAssignment.id > _scan_after)
    async with platform_session("rooms.assignment_recovery") as platform:
        rows = (await platform.execute(query)).all()
    # A repeatedly failing lane cannot consume the whole batch on every tick.
    _scan_after = rows[-1][0] if len(rows) == _BATCH_SIZE else None
    for assignment_id, tenant_id, org_id, requester_id in rows:
        context = OrgContext(tenant_id=tenant_id, org_id=org_id, user_id=requester_id)
        try:
            async with tenant_session(context) as db:
                await dispatch_room_assignment(db, assignment_id)
                await db.commit()
        except Exception as error:  # noqa: BLE001 - the failed admission has rolled back
            try:
                async with tenant_session(context) as db:
                    if await settle_queued_dispatch_denial(db, context, assignment_id, error):
                        await db.commit()
                        continue
            except Exception as settlement_error:  # noqa: BLE001 - isolate this lane
                logger.warning(
                    "Room dispatch denial check failed assignment_id=%s error=%s",
                    assignment_id,
                    type(settlement_error).__name__,
                )
            logger.warning(
                "Room assignment recovery deferred assignment_id=%s error=%s",
                assignment_id,
                type(error).__name__,
            )
