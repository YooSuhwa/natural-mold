"""Read one recipient's fixed journal horizon and recover its next application position."""

from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from app.authz.org_context import OrgContext
from app.authz.room_access import room_not_found
from app.schemas.room_timeline import RoomHistoryPage
from app.security.room_timeline_cursor import (
    TimelinePosition,
    open_position,
    seal_position,
    snapshot_required,
)
from app.services.room_timeline_messages import visible_thread_root
from app.services.room_timeline_projection import (
    TimelinePage,
    TimelineScope,
    project_around,
    project_timeline_page,
)


async def snapshot_page(
    db: AsyncSession,
    actor: OrgContext,
    scope: TimelineScope,
    horizon: int,
    *,
    limit: int,
    before: str | None,
    around: UUID | None,
    after: str | None = None,
) -> tuple[TimelinePage, int]:
    if scope.thread_id is not None and not await visible_thread_root(db, scope, scope.thread_id):
        raise room_not_found()
    through = horizon
    anchor = None
    token = before if before is not None else after
    if token is not None:
        position = open_position(
            token,
            actor,
            scope.room_id,
            scope.assignment_id,
            scope.visibility_digest,
            "history" if before is not None else "history_after",
        )
        if position.through > horizon:
            raise snapshot_required()
        through, anchor = position.through, position.position
    if around is not None:
        page = await project_around(
            db, actor, scope, through=through, message_id=around, limit=limit
        )
    else:
        page = await project_timeline_page(
            db,
            actor,
            scope,
            through=through,
            before=anchor if before is not None else None,
            after=anchor if after is not None else None,
            limit=limit,
        )
    return page, through


def snapshot_response(
    actor: OrgContext, scope: TimelineScope, page: TimelinePage, through: int
) -> RoomHistoryPage:
    args = actor, scope.room_id, scope.assignment_id, scope.visibility_digest
    return RoomHistoryPage(
        room_id=scope.room_id,
        assignment_id=scope.assignment_id,
        thread_id=scope.thread_id,
        messages=page.messages,
        assignments=page.assignments,
        progress=page.progress,
        items=page.items,
        participants=page.participants,
        cursor=seal_position(*args, "stream", TimelinePosition(through, through)),
        after_cursor=(
            seal_position(*args, "history_after", TimelinePosition(through, page.next_after))
            if page.next_after is not None
            else None
        ),
        next_cursor=(
            seal_position(*args, "history", TimelinePosition(through, page.next_before))
            if page.next_before is not None
            else None
        ),
    )
