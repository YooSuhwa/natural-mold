"""Assert the frozen and current output audience for a run created through the Room API."""

from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.room_work import RoomAssignment
from app.models.room_work_execution import RoomAssignmentRun
from app.services.room_result_grade import current_room_result_is_public


async def assert_run_output_grade(
    db: AsyncSession, run_id: UUID, *, at_claim: bool, current: bool
) -> None:
    physical, assignment = (
        await db.execute(
            select(RoomAssignmentRun, RoomAssignment)
            .join(RoomAssignment, RoomAssignment.id == RoomAssignmentRun.assignment_id)
            .where(RoomAssignmentRun.run_id == run_id)
        )
    ).one()
    assert physical.room_output_public_eligible is at_claim
    assert (
        await current_room_result_is_public(db, assignment=assignment, physical=physical) is current
    )
