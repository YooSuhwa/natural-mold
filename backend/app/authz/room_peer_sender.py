"""Server-recorded origin of an input sent from a Room parent to a child assignment."""

from dataclasses import dataclass
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.room_peer_delegation import RoomPeerDelegation
from app.models.room_result import RoomAssignmentResult
from app.models.room_work import RoomAssignment
from app.models.room_work_execution import RoomAssignmentRun

ROOM_PEER_QUESTION = "room_peer_question"
ROOM_HANDOFF = "room_handoff"


@dataclass(frozen=True, slots=True)
class RoomPeerSender:
    task_id: UUID
    run_id: UUID
    conversation_id: UUID
    source: str = ROOM_PEER_QUESTION


async def peer_sender(db: AsyncSession, child_id: UUID, room_id: UUID) -> RoomPeerSender | None:
    peer, physical = RoomPeerDelegation, RoomAssignmentRun
    row = (
        await db.execute(
            select(physical.task_id, physical.run_id, physical.conversation_id)
            .join(peer, peer.parent_run_id == physical.run_id)
            .where(
                peer.child_assignment_id == child_id,
                peer.room_id == room_id,
                physical.room_id == room_id,
                physical.task_id == peer.parent_task_id,
                physical.request_id == peer.request_id,
                physical.assignment_id == peer.parent_assignment_id,
                physical.tenant_id == peer.tenant_id,
                physical.org_id == peer.org_id,
            )
        )
    ).one_or_none()
    return RoomPeerSender(*row) if row is not None else None


async def handoff_sender(
    db: AsyncSession, assignment_id: UUID, room_id: UUID
) -> RoomPeerSender | None:
    from app.schemas.room_handoff import RoomHandoff
    from app.services.room_handoffs import handoff_command

    assignment = await db.get(RoomAssignment, assignment_id)
    if assignment is None or assignment.room_id != room_id:
        return None
    command = await handoff_command(db, assignment)
    if command is None:
        return None
    ref = RoomHandoff.model_validate(command.snapshot["handoff"])
    result = await db.scalar(
        select(RoomAssignmentResult).where(
            RoomAssignmentResult.id == ref.result_id,
            RoomAssignmentResult.version == ref.version,
            RoomAssignmentResult.assignment_id == command.expected_assignment_id,
            RoomAssignmentResult.room_id == room_id,
            RoomAssignmentResult.request_id == assignment.request_id,
            RoomAssignmentResult.tenant_id == assignment.tenant_id,
            RoomAssignmentResult.org_id == assignment.org_id,
        )
    )
    return (
        RoomPeerSender(assignment.task_id, result.run_id, result.conversation_id, ROOM_HANDOFF)
        if result
        else None
    )
