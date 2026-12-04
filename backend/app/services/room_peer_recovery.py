"""Recover committed peer waits after a parent worker has released its turn."""

import logging
from uuid import UUID

from sqlalchemy import and_, or_, select
from sqlalchemy.orm import aliased

from app.authz.conversation_agent_checks import current_authz
from app.authz.org_context import OrgContext
from app.database import platform_session, tenant_session
from app.models.room_peer_delegation import RoomPeerDelegation
from app.models.room_result import RoomAssignmentResult
from app.models.room_work import RoomAssignment, RoomRequest
from app.models.room_work_execution import RoomAssignmentRun
from app.services.room_peer_child import start_parked_peer_child
from app.services.room_peer_failure import (
    TERMINAL_PEER_FAILURES,
    retire_ended_parent,
    retire_failed_peer,
)
from app.services.room_peer_reply import record_child_reply

logger = logging.getLogger(__name__)
_BATCH_SIZE = 32
_scan_after: UUID | None = None


async def recover_parked_peer_children() -> None:
    global _scan_after  # noqa: PLW0603 - progress across bounded API leader sweeps
    peer = RoomPeerDelegation
    latest_child_run = (
        select(RoomAssignmentRun.run_id)
        .where(RoomAssignmentRun.assignment_id == peer.child_assignment_id)
        .order_by(RoomAssignmentRun.request_run_number.desc())
        .limit(1)
        .correlate(peer)
        .scalar_subquery()
    )
    child = aliased(RoomAssignment)
    failed = or_(
        child.status.in_(TERMINAL_PEER_FAILURES),
        child.is_current.is_(False),
        child.wait_reason == "result_unknown",
    )
    parent_ended = or_(
        RoomAssignment.status.in_((*TERMINAL_PEER_FAILURES, "completed")),
        RoomAssignment.is_current.is_(False),
    )
    query = (
        select(
            peer.id,
            peer.room_id,
            peer.tenant_id,
            peer.org_id,
            RoomRequest.requester_user_id,
            RoomAssignmentResult.id,
            failed.label("child_failed"),
            parent_ended.label("parent_ended"),
        )
        .join(RoomRequest, RoomRequest.id == peer.request_id)
        .join(RoomAssignment, RoomAssignment.id == peer.parent_assignment_id)
        .outerjoin(child, child.id == peer.child_assignment_id)
        .outerjoin(RoomAssignmentResult, RoomAssignmentResult.run_id == latest_child_run)
        .where(
            or_(
                and_(parent_ended, peer.status.in_(("accepted", "approval", "waiting", "replied"))),
                and_(
                    RoomAssignment.is_current,
                    RoomAssignment.status == "waiting",
                    RoomAssignment.wait_reason == "peer_reply",
                    RoomAssignment.hold_reason.is_(None),
                    or_(
                        and_(peer.status == "accepted", peer.child_task_id.is_(None)),
                        and_(
                            peer.status == "waiting",
                            or_(RoomAssignmentResult.id.is_not(None), failed),
                        ),
                    ),
                ),
            )
        )
        .order_by(peer.id)
        .limit(_BATCH_SIZE)
    )
    if _scan_after is not None:
        query = query.where(peer.id > _scan_after)
    async with platform_session("rooms.peer_recovery") as platform:
        rows = (await platform.execute(query)).all()
    _scan_after = rows[-1][0] if len(rows) == _BATCH_SIZE else None
    for (
        receipt_id,
        room_id,
        tenant_id,
        org_id,
        requester_id,
        result_id,
        child_failed,
        ended,
    ) in rows:
        actor = OrgContext(tenant_id=tenant_id, org_id=org_id, user_id=requester_id)
        try:
            async with tenant_session(actor) as db:
                if ended:
                    await retire_ended_parent(db, actor, room_id, receipt_id)
                elif child_failed:
                    await retire_failed_peer(db, actor, room_id, receipt_id)
                elif result_id is None:
                    await start_parked_peer_child(db, actor, receipt_id, authz=current_authz())
                else:
                    await record_child_reply(
                        db, actor, receipt_id, result_id, authz=current_authz()
                    )
                await db.commit()
        except Exception as error:  # noqa: BLE001 - a different parent can still make progress
            logger.warning(
                "Room peer child deferred receipt_id=%s error=%s", receipt_id, type(error).__name__
            )
