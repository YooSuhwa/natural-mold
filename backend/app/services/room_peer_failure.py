"""Close the exact pending parent when the peer cannot supply a reply."""

from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.approvals.room_waits import cancel_assignment_approvals
from app.authz.org_context import OrgContext
from app.authz.organization_execution_gateway import lock_room_command
from app.models.conversation_run import ConversationRun
from app.models.room_peer_delegation import RoomPeerDelegation
from app.models.room_work import RoomAssignment, RoomRequest
from app.models.room_work_wait import RoomQuestionWait
from app.services.room_result_grade import latest_room_result_run

TERMINAL_PEER_FAILURES = ("failed", "rejected", "canceled")


async def retire_failed_peer(
    db: AsyncSession, actor: OrgContext, room_id: UUID, peer_id: UUID
) -> bool:
    await lock_room_command(db, actor, room_id)
    peer = await db.scalar(
        select(RoomPeerDelegation)
        .join(RoomRequest, RoomRequest.id == RoomPeerDelegation.request_id)
        .where(
            RoomPeerDelegation.id == peer_id,
            RoomPeerDelegation.room_id == room_id,
            RoomPeerDelegation.tenant_id == actor.tenant_id,
            RoomPeerDelegation.org_id == actor.org_id,
            RoomPeerDelegation.status == "waiting",
            RoomRequest.requester_user_id == actor.user_id,
        )
        .with_for_update()
    )
    if peer is None or peer.child_assignment_id is None:
        return False
    child = await db.get_one(RoomAssignment, peer.child_assignment_id, with_for_update=True)
    ambiguous = child.status == "waiting" and child.wait_reason == "result_unknown"
    if (
        child.is_current
        and child.status not in TERMINAL_PEER_FAILURES
        and not ambiguous
        or child.task_id != peer.child_task_id
        or child.request_id != peer.request_id
    ):
        return False
    parent = await db.get_one(RoomAssignment, peer.parent_assignment_id, with_for_update=True)
    wait = await db.get(RoomQuestionWait, peer.id, with_for_update=True)
    run = await db.get(ConversationRun, peer.parent_run_id)
    if (
        not parent.is_current
        or parent.status != "waiting"
        or parent.wait_reason != "peer_reply"
        or parent.hold_reason
        or wait is None
        or wait.kind != "peer_reply"
        or wait.status != "pending"
        or wait.run_id != peer.parent_run_id
        or wait.assignment_id != parent.id
        or wait.target_user_id != actor.user_id
        or run is None
        or run.status != "interrupted"
        or run.interrupt_id != wait.interrupt_id
        or (run.metadata_json or {}).get("room_peer_wait")
        != {"receipt": str(peer.id), "interrupt": wait.interrupt_id}
        or not await latest_room_result_run(db, parent, run.id)
    ):
        return False
    peer.status = "closed"
    await cancel_assignment_approvals(db, parent.id, reason="peer_unavailable")
    parent.status = "waiting" if ambiguous else "failed"
    parent.wait_reason = "result_unknown" if ambiguous else None
    parent.outcome = "peer_result_unknown" if ambiguous else "peer_unavailable"
    parent.force_new_conversation = True
    await db.flush()
    return True


async def retire_ended_parent(
    db: AsyncSession, actor: OrgContext, room_id: UUID, peer_id: UUID
) -> bool:
    from app.services.room_work_stop import stop_assignment

    await lock_room_command(db, actor, room_id)
    peer = await db.scalar(
        select(RoomPeerDelegation)
        .join(RoomRequest, RoomRequest.id == RoomPeerDelegation.request_id)
        .where(
            RoomPeerDelegation.id == peer_id,
            RoomPeerDelegation.room_id == room_id,
            RoomPeerDelegation.org_id == actor.org_id,
            RoomPeerDelegation.tenant_id == actor.tenant_id,
            RoomRequest.requester_user_id == actor.user_id,
            RoomPeerDelegation.status.in_(("accepted", "approval", "waiting", "replied")),
        )
        .with_for_update()
    )
    if peer is None:
        return False
    parent = await db.get_one(RoomAssignment, peer.parent_assignment_id, with_for_update=True)
    if parent.is_current and parent.status not in (*TERMINAL_PEER_FAILURES, "completed"):
        return False
    if peer.child_assignment_id is not None:
        child = await db.get_one(RoomAssignment, peer.child_assignment_id, with_for_update=True)
        if (child.task_id, child.request_id, child.room_id) != (
            peer.child_task_id,
            peer.request_id,
            room_id,
        ):
            return False
        if (
            child.is_current
            and child.status in ("queued", "running", "waiting")
            and child.wait_reason != "result_unknown"
        ):
            await stop_assignment(db, child)
    peer.status = "closed"
    await db.flush()
    return True
