"""Server-recorded origin of an input sent from a Room parent to a child assignment."""

from collections.abc import Collection, Sequence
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
    return (await peer_senders(db, [child_id], room_id)).get(child_id)


async def peer_senders(
    db: AsyncSession, child_ids: Collection[UUID], room_id: UUID
) -> dict[UUID, RoomPeerSender]:
    peer, physical = RoomPeerDelegation, RoomAssignmentRun
    rows = await db.execute(
        select(
            peer.child_assignment_id,
            physical.task_id,
            physical.run_id,
            physical.conversation_id,
        )
        .join(peer, peer.parent_run_id == physical.run_id)
        .where(
            peer.child_assignment_id.in_(child_ids),
            peer.room_id == room_id,
            physical.room_id == room_id,
            physical.task_id == peer.parent_task_id,
            physical.request_id == peer.request_id,
            physical.assignment_id == peer.parent_assignment_id,
            physical.tenant_id == peer.tenant_id,
            physical.org_id == peer.org_id,
        )
    )
    return {child_id: RoomPeerSender(*sender) for child_id, *sender in rows}


async def handoff_sender(
    db: AsyncSession, assignment_id: UUID, room_id: UUID
) -> RoomPeerSender | None:
    assignment = await db.get(RoomAssignment, assignment_id)
    if assignment is None or assignment.room_id != room_id:
        return None
    return (await handoff_senders(db, [assignment])).get(assignment_id)


async def handoff_senders(
    db: AsyncSession, assignments: Sequence[RoomAssignment]
) -> dict[UUID, RoomPeerSender]:
    from app.schemas.room_handoff import RoomHandoff
    from app.services.room_handoffs import handoff_commands

    commands = await handoff_commands(db, assignments)
    if not commands:
        return {}
    refs = {
        ident: RoomHandoff.model_validate(command.snapshot["handoff"])
        for ident, command in commands.items()
    }
    row = RoomAssignmentResult
    published = {
        (result.id, result.version): result
        for result in await db.scalars(
            select(row).where(row.id.in_([ref.result_id for ref in refs.values()]))
        )
    }
    found = {}
    for attempt in assignments:
        if (ref := refs.get(attempt.id)) is None:
            continue
        result = published.get((ref.result_id, ref.version))
        if result is not None and (
            result.assignment_id,
            result.room_id,
            result.request_id,
            result.tenant_id,
            result.org_id,
        ) == (
            commands[attempt.id].expected_assignment_id,
            attempt.room_id,
            attempt.request_id,
            attempt.tenant_id,
            attempt.org_id,
        ):
            found[attempt.id] = RoomPeerSender(
                attempt.task_id, result.run_id, result.conversation_id, ROOM_HANDOFF
            )
    return found
