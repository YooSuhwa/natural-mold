"""Record permitted physical provider sends for which the SDK returns no usage receipt."""

from uuid import UUID

from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.conversation_run import ConversationRun
from app.models.room_work_execution import RoomAssignmentRun


async def record_unmetered_room_call(
    db: AsyncSession, *, run_id: UUID, room_id: UUID, request_id: UUID, assignment_id: UUID
) -> None:
    """Commit with admission before the send; transport failure leaves its price unknown."""
    active = select(ConversationRun.id).where(
        ConversationRun.id == run_id,
        ConversationRun.is_active.is_(True),
        ConversationRun.status == "running",
    )
    marked = await db.scalar(
        update(RoomAssignmentRun)
        .where(
            RoomAssignmentRun.run_id == run_id,
            RoomAssignmentRun.room_id == room_id,
            RoomAssignmentRun.request_id == request_id,
            RoomAssignmentRun.assignment_id == assignment_id,
            active.exists(),
        )
        .values(unmeasured_aux_calls=RoomAssignmentRun.unmeasured_aux_calls + 1)
        .returning(RoomAssignmentRun.id)
    )
    if marked is None:
        raise PermissionError("room provider send no longer has an active billing assignment")
