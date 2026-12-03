"""Server-recorded origin of an input sent from a Room parent to a child assignment."""

from dataclasses import dataclass
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.room_peer_delegation import RoomPeerDelegation
from app.models.room_work_execution import RoomAssignmentRun

ROOM_PEER_QUESTION = "room_peer_question"


@dataclass(frozen=True, slots=True)
class RoomPeerSender:
    task_id: UUID
    run_id: UUID
    conversation_id: UUID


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
