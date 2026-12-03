"""Recover committed peer waits after a parent worker has released its turn."""

import logging
from uuid import UUID

from sqlalchemy import select

from app.authz.conversation_agent_checks import current_authz
from app.authz.org_context import OrgContext
from app.database import platform_session, tenant_session
from app.models.room_peer_delegation import RoomPeerDelegation
from app.models.room_work import RoomAssignment, RoomRequest
from app.services.room_peer_child import start_parked_peer_child

logger = logging.getLogger(__name__)
_BATCH_SIZE = 32
_scan_after: UUID | None = None


async def recover_parked_peer_children() -> None:
    global _scan_after  # noqa: PLW0603 - progress across bounded API leader sweeps
    peer = RoomPeerDelegation
    query = (
        select(peer.id, peer.tenant_id, peer.org_id, RoomRequest.requester_user_id)
        .join(RoomRequest, RoomRequest.id == peer.request_id)
        .join(RoomAssignment, RoomAssignment.id == peer.parent_assignment_id)
        .where(
            peer.status == "accepted",
            peer.child_task_id.is_(None),
            RoomAssignment.is_current,
            RoomAssignment.status == "waiting",
            RoomAssignment.wait_reason == "peer_reply",
            RoomAssignment.hold_reason.is_(None),
        )
        .order_by(peer.id)
        .limit(_BATCH_SIZE)
    )
    if _scan_after is not None:
        query = query.where(peer.id > _scan_after)
    async with platform_session("rooms.peer_recovery") as platform:
        rows = (await platform.execute(query)).all()
    _scan_after = rows[-1][0] if len(rows) == _BATCH_SIZE else None
    for receipt_id, tenant_id, org_id, requester_id in rows:
        actor = OrgContext(tenant_id=tenant_id, org_id=org_id, user_id=requester_id)
        try:
            async with tenant_session(actor) as db:
                await start_parked_peer_child(db, actor, receipt_id, authz=current_authz())
                await db.commit()
        except Exception as error:  # noqa: BLE001 - a different parent can still make progress
            logger.warning(
                "Room peer child deferred receipt_id=%s error=%s", receipt_id, type(error).__name__
            )
