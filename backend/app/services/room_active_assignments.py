"""All currently active work visible to one room reader, independent of timeline pagination."""

from collections import Counter
from uuid import UUID

from sqlalchemy import Select, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.authz.org_context import OrgContext
from app.models.room_journal import RoomEvent
from app.models.room_work import RoomAssignment
from app.schemas.room_timeline import RoomTimelineAssignment
from app.schemas.room_work_items import (
    OfficeCollaborationAssignments,
    RoomActiveAssignment,
    RoomActiveAssignments,
    RoomActiveCollaboration,
)
from app.services.room_timeline_assignments import (
    current_wait_candidates,
    project_assignment,
    project_item,
)
from app.services.room_timeline_messages import room_work_message_label
from app.services.room_timeline_scope import RoomTimelineScope


def _latest_assignment_events(
    actor: OrgContext, scope: RoomTimelineScope
) -> Select[tuple[RoomEvent]]:
    a, e = RoomAssignment, RoomEvent
    latest = (
        select(e.id)
        .where(
            e.room_id == a.room_id,
            e.org_id == a.org_id,
            e.tenant_id == a.tenant_id,
            e.assignment_id == a.id,
            e.request_id == a.request_id,
            e.kind == "assignment.status",
            e.origin_kind == "assignment",
            e.origin_id == a.id,
        )
        .correlate(a)
        .order_by(e.seq.desc())
        .limit(1)
    )
    public = latest.where(e.audience == "room", e.recipient_user_id.is_(None)).scalar_subquery()
    private = latest.where(
        e.audience == "requester", e.recipient_user_id == actor.user_id
    ).scalar_subquery()
    return (
        select(e)
        .select_from(a)
        .join(e, or_(e.id == public, e.id == private))
        .where(
            a.room_id == scope.room_id,
            a.tenant_id == actor.tenant_id,
            a.org_id == actor.org_id,
        )
        .order_by(a.id, e.seq.desc())
    )


async def read_office_collaboration(
    db: AsyncSession, actor: OrgContext, scope: RoomTimelineScope, assignment_ids: tuple[UUID, ...]
) -> OfficeCollaborationAssignments:
    """Reproject the displayed attempts, including completed or superseded work."""
    scope.require_actor(actor)
    events = await db.scalars(
        _latest_assignment_events(actor, scope).where(RoomAssignment.id.in_(assignment_ids))
    )
    visible: dict[UUID, RoomTimelineAssignment] = {}
    for event in events:
        if event.assignment_id in visible:
            continue
        entry = await project_assignment(db, actor, scope, event)
        if entry is not None:
            collaboration = RoomActiveCollaboration.from_assignment(entry)
            entry.peer_exchanges = collaboration.peer_exchanges if collaboration else []
            entry.handoff = collaboration.handoff if collaboration else None
            entry.plan_step = collaboration.plan_step if collaboration else None
            visible[entry.id] = entry
    return OfficeCollaborationAssignments(
        assignments=[visible[key] for key in dict.fromkeys(assignment_ids) if key in visible]
    )


async def active_assignments(
    db: AsyncSession,
    actor: OrgContext,
    scope: RoomTimelineScope,
    *,
    include_decisions: bool = False,
    include_collaboration: bool = False,
) -> RoomActiveAssignments:
    scope.require_actor(actor)
    events = await db.scalars(
        _latest_assignment_events(actor, scope).where(
            RoomAssignment.is_current.is_(True),
            RoomAssignment.status.in_(("queued", "running", "waiting")),
        )
    )
    rows: dict[UUID, RoomActiveAssignment] = {}
    for event in events:
        if event.assignment_id in rows:
            continue
        # A formerly entitled requester can still have a newer private journal entry.
        # If it fails current projection, try the public status for that attempt.
        entry = await project_assignment(
            db,
            actor,
            scope,
            event,
            surface="active_collaboration" if include_collaboration else "active",
        )
        if entry is None or entry.status not in ("queued", "running", "waiting"):
            continue
        label = await room_work_message_label(db, scope, entry.message_id)
        rows[entry.id] = RoomActiveAssignment(
            assignment_id=entry.id,
            task_id=entry.task_id,
            message_id=entry.message_id,
            attempt_no=entry.attempt_no,
            version=entry.version,
            status=entry.status,
            assignee=entry.assignee,
            wait_reason=entry.wait_reason,
            detail_allowed=entry.detail_allowed,
            collaboration=RoomActiveCollaboration.from_assignment(entry)
            if include_collaboration
            else None,
            thread_id=label[0] if label else None,
            message_label=label[1] if label else None,
        )
    if include_decisions and scope.writable:
        waiting = [
            row.assignment_id
            for row in rows.values()
            if row.status == "waiting" and row.detail_allowed
        ]
        if waiting:
            candidates = (
                await db.scalars(
                    current_wait_candidates(actor, scope).where(
                        RoomEvent.assignment_id.in_(waiting), RoomEvent.is_current.is_(True)
                    )
                )
            ).all()
            counts = Counter(event.assignment_id for event in candidates)
            for event in candidates:
                assignment_id = event.assignment_id
                if (
                    assignment_id is None
                    or counts[assignment_id] != 1
                    or rows[assignment_id].attempt_no != event.attempt_no
                ):
                    continue
                # A pending journal event alone does not establish decision authority.
                # The issuer checks the live interrupt and its recipient before projecting it.
                item = await project_item(db, actor, scope, event)
                if item is not None and item.can_decide:
                    rows[assignment_id].can_decide = True
    return RoomActiveAssignments(items=list(rows.values()))
