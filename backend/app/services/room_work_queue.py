"""Serialize room assignments for each agent and give resuming assignments precedence."""

from uuid import UUID

from sqlalchemy import Select, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import aliased

from app.authz.org_context import OrgContext
from app.authz.organization_execution_gateway import lock_room_command
from app.authz.room_execution_context import RoomExecutionContext
from app.models.room_work import RoomAssignment, RoomRequest


def ready_room_assignment_ids() -> Select[tuple[UUID]]:
    """One head per free room/agent, across all requests and their different owners."""
    peer = aliased(RoomAssignment)
    same_lane = (
        peer.room_id == RoomAssignment.room_id,
        peer.agent_id == RoomAssignment.agent_id,
    )
    busy = (
        select(peer.id)
        .where(*same_lane, peer.status == "running")
        .correlate(RoomAssignment)
        .exists()
    )
    head = (
        select(peer.id)
        .where(*same_lane, peer.status == "queued", peer.wait_reason == "turn", peer.is_current)
        .order_by(peer.queue_priority.desc(), peer.queued_at, peer.id)
        .limit(1)
        .correlate(RoomAssignment)
        .scalar_subquery()
    )
    return select(RoomAssignment.id).where(
        RoomAssignment.status == "queued",
        RoomAssignment.wait_reason == "turn",
        RoomAssignment.is_current,
        ~busy,
        RoomAssignment.id == head,
    )


async def claim_room_assignment_slot(
    db: AsyncSession, assignment_id: UUID, *, context: OrgContext
) -> bool:
    """Reserve an eligible assignment through the caller's inbox transaction.

    The caller checks execution permissions and budgets. Rechecking the queue
    after the room lock serializes admission with concurrent submissions, human
    decisions and releases. A stop in progress keeps the slot until acknowledged.
    """
    if isinstance(context, RoomExecutionContext) and (
        context.assignment_id != assignment_id or context.access != "execute"
    ):
        return False
    room_id = await db.scalar(
        select(RoomAssignment.room_id)
        .join(RoomRequest, RoomRequest.id == RoomAssignment.request_id)
        .where(
            RoomAssignment.id == assignment_id,
            RoomAssignment.org_id == context.org_id,
            RoomAssignment.tenant_id == context.tenant_id,
            RoomRequest.requester_user_id == context.user_id,
        )
    )
    if room_id is None:
        return False
    await lock_room_command(db, context, room_id)
    assignment = await db.scalar(
        select(RoomAssignment)
        .where(RoomAssignment.id == assignment_id, RoomAssignment.room_id == room_id)
        .with_for_update(of=RoomAssignment)
        .execution_options(populate_existing=True)
    )
    if assignment is None or not assignment.is_current:
        return False
    if assignment.status == "running":
        return assignment.wait_reason is None
    ready_id = await db.scalar(
        ready_room_assignment_ids().where(RoomAssignment.id == assignment_id)
    )
    if ready_id is None:
        return False
    assignment.status = "running"
    assignment.wait_reason = None
    await db.flush()
    return True
