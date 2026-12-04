"""Record the server's usage-limit stop against the physical Room run that hit it."""

from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.authz.room_execution_context import RoomExecutionContext
from app.chat_recovery.fence import RunOwnershipLost, current_run_fence, run_fence_statement
from app.models.conversation_run import ConversationRun
from app.models.room_work import RoomAssignment
from app.models.room_work_execution import RoomAssignmentRun


async def record_room_quota_stop(db: AsyncSession, room: RoomExecutionContext) -> None:
    run, link, assignment = ConversationRun, RoomAssignmentRun, RoomAssignment
    fence = current_run_fence()
    if room.access != "execute" or room.run_id is None:
        raise RunOwnershipLost("Room usage stop requires an executing run")
    # Serialize with both takeover and terminal projection. Only the physical run
    # needs a lock; the marker belongs to its immutable assignment link.
    owned_run = (
        run_fence_statement(fence).with_only_columns(run.id)
        if fence is not None
        else select(run.id).where(run.owner_generation == 0)
    )
    link_id = await db.scalar(
        owned_run.select_from(run)
        .join(link, link.run_id == run.id)
        .join(assignment, assignment.id == link.assignment_id)
        .with_only_columns(link.id)
        .where(
            run.id == room.run_id,
            run.conversation_id == room.conversation_id,
            run.org_id == room.org_id,
            run.tenant_id == room.tenant_id,
            run.user_id == room.user_id,
            run.agent_id == room.agent_id,
            run.run_source == room.attribution_source,
            run.is_active.is_(True),
            run.status == "running",
            link.assignment_id == room.assignment_id,
            link.binding_id == room.binding_id,
            assignment.is_current.is_(True),
            assignment.status == "running",
            assignment.wait_reason.is_(None),
        )
        .with_for_update(of=run)
    )
    if link_id is None:
        raise RunOwnershipLost("Room usage stop no longer owns this run")
    await db.execute(update(link).where(link.id == link_id).values(stop_code="quota_exceeded"))
