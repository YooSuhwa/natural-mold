"""Check the physical predecessors before another attempt can inherit their checkpoint."""

from sqlalchemy import and_, or_, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import aliased, load_only

from app.authz.org_context import OrgContext
from app.authz.room_execution_wait import check_resumed_room_intent
from app.exceptions import NotFoundError
from app.models.conversation_run import ConversationRun
from app.models.room_work import RoomAssignment
from app.models.room_work_execution import RoomAssignmentRun, RoomExecutionBinding


async def can_inherit_room_runs(
    db: AsyncSession, binding: RoomExecutionBinding, actor: OrgContext
) -> bool:
    run, link = ConversationRun, RoomAssignmentRun
    bound = select(link.id).where(
        link.run_id == run.id,
        link.conversation_id == run.conversation_id,
        link.binding_id == binding.id,
        link.parent_run_id.is_not_distinct_from(run.parent_run_id),
    )
    successor = aliased(RoomAssignmentRun)
    resumed = (
        select(successor.id)
        .join(
            link,
            and_(
                link.run_id == successor.parent_run_id,
                link.assignment_id == successor.assignment_id,
                link.binding_id == successor.binding_id,
                link.request_run_number < successor.request_run_number,
            ),
        )
        .where(link.run_id == run.id, link.binding_id == binding.id)
    )
    # A stray native run can have advanced the checkpoint even if no assignment
    # observer saw it. It cannot authorize inheriting this conversation.
    unsafe = select(run.id).where(
        run.conversation_id == binding.conversation_id,
        or_(
            ~bound.exists(),
            run.user_id != actor.user_id,
            run.org_id != actor.org_id,
            run.tenant_id != actor.tenant_id,
            run.agent_id.is_distinct_from(binding.agent_id),
            run.run_source.is_distinct_from("CHAT"),
            ~or_(
                (run.source == "chat") & run.parent_run_id.is_(None),
                (run.source == "resume") & run.parent_run_id.is_not(None),
            ),
            (run.status == "interrupted") & ~resumed.exists(),
            run.cancel_requested_at.is_not(None) & run.cancellation_acknowledged_at.is_(None),
        ),
    )
    if await db.scalar(select(unsafe.exists())):
        return False

    parent = aliased(ConversationRun)
    resumptions = await db.execute(
        select(run, parent, RoomAssignment)
        .select_from(run)
        .join(parent, parent.id == run.parent_run_id)
        .join(link, link.run_id == run.id)
        .join(RoomAssignment, RoomAssignment.id == link.assignment_id)
        .where(run.conversation_id == binding.conversation_id, run.source == "resume")
        .options(
            load_only(
                run.id,
                run.source,
                run.parent_run_id,
                run.status,
                run.conversation_id,
                run.user_id,
                run.agent_id,
                run.org_id,
                run.tenant_id,
                raiseload=True,
            ),
            load_only(
                parent.id,
                parent.status,
                parent.conversation_id,
                parent.user_id,
                parent.agent_id,
                parent.org_id,
                parent.tenant_id,
                raiseload=True,
            ),
        )
    )
    for child, predecessor, attempt in resumptions:
        try:
            await check_resumed_room_intent(db, child, predecessor, attempt)
        except NotFoundError:
            return False
    return True
