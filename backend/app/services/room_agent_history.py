"""Expose each assignee's exact attempts, using the same recipients as its timeline and files."""

from uuid import UUID

from sqlalchemy import and_, case, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.authz.org_context import OrgContext
from app.models.room_journal import RoomEvent
from app.models.room_work import RoomAssignment
from app.schemas.room_work_items import RoomAgentWork, RoomAgentWorkPage
from app.services.room_file_publications import list_files
from app.services.room_timeline_assignments import project_assignment, project_result
from app.services.room_timeline_messages import room_work_message_label
from app.services.room_timeline_scope import RoomTimelineScope


async def agent_history(
    db: AsyncSession,
    actor: OrgContext,
    scope: RoomTimelineScope,
    agent_id: UUID,
    current: bool,
    offset: int,
    limit: int,
) -> RoomAgentWorkPage:
    scope.require_actor(actor)
    a, e = RoomAssignment, RoomEvent
    events = select(e).where(
        e.tenant_id == actor.tenant_id,
        e.org_id == actor.org_id,
        e.room_id == scope.room_id,
    )
    public = and_(e.audience == "room", e.recipient_user_id.is_(None))
    personal = and_(e.audience == "requester", e.recipient_user_id == actor.user_id)
    attempts = await db.scalars(
        select(a)
        .where(
            a.tenant_id == actor.tenant_id,
            a.org_id == actor.org_id,
            a.room_id == scope.room_id,
            a.agent_id == agent_id,
            a.is_current.is_(current),
        )
        .order_by(a.created_at.desc(), a.id.desc())
    )
    page = []
    skipped = 0
    for attempt in attempts:
        source = events.where(e.assignment_id == attempt.id, e.request_id == attempt.request_id)
        # Peer replies only have a requester status. project_assignment also
        # checks current detail authority before returning a private entry.
        event = await db.scalar(
            source.where(
                or_(public, personal),
                e.kind == "assignment.status",
                e.origin_kind == "assignment",
                e.origin_id == attempt.id,
                e.attempt_no == attempt.attempt_no,
            )
            .order_by(case((public, 0), else_=1), e.seq.desc())
            .limit(1)
        )
        if event is None:
            continue
        entry = await project_assignment(db, actor, scope, event)
        if entry is None:
            continue
        label = await room_work_message_label(db, scope, entry.message_id)
        if label is None:
            continue
        if skipped < offset:
            skipped += 1
            continue
        if len(page) == limit:
            return RoomAgentWorkPage(items=page, has_more=True)
        ids = []
        for published in await db.scalars(
            source.where(public, e.kind == "result.published").order_by(e.seq)
        ):
            result = await project_result(db, actor, scope, published)
            if (
                result is not None
                and result[1] is not None
                and result[1].assignment_id == attempt.id
                and result[1].id not in ids
            ):
                ids.append(result[1].id)
        files = await list_files(
            db, actor, room_id=scope.room_id, authz=scope.authz, assignment_id=attempt.id
        )
        page.append(
            RoomAgentWork(
                assignment=entry,
                thread_id=label[0],
                message_label=label[1],
                current=attempt.is_current,
                created_at=attempt.created_at,
                updated_at=attempt.updated_at,
                result_ids=ids,
                files=[f for f in files if f.related_assignment_id == attempt.id],
            )
        )
    return RoomAgentWorkPage(items=page, has_more=False)
