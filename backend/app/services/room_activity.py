"""Current recipient indicators used by both Projects surfaces, including off-page decisions."""

from datetime import UTC, datetime
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.authz.notifications import RETENTION
from app.authz.org_context import OrgContext
from app.authz.room_access import authorize_room
from app.authz.service import AuthzService
from app.exceptions import AppError
from app.models.notification import Notification
from app.models.room import Room
from app.models.room_journal import RoomEvent
from app.models.room_work import RoomAssignment, RoomRequest
from app.schemas.room import RoomActivity, RoomPage, RoomSummary
from app.services.room_notifications import ROOM_EVENT_TARGET, notice_links
from app.services.room_read_positions import first_unread_message
from app.services.room_timeline_scope import timeline_scope
from app.services.room_timeline_work_scope import timeline_work_source
from app.services.room_work_items import work_items


async def _activity(
    db: AsyncSession, actor: OrgContext, authz: AuthzService, room: Room
) -> RoomActivity:
    scope = await timeline_scope(db, actor, room_id=room.id, authz=authz)
    decisions = await work_items(db, actor, scope, "decisions", 0, 1)
    unread = await first_unread_message(db, actor, scope, room.journal_seq)
    rows = await db.scalars(
        select(Notification)
        .join(RoomEvent, RoomEvent.id == Notification.target_id)
        .where(
            Notification.user_id == actor.user_id,
            Notification.tenant_id == actor.tenant_id,
            Notification.org_id == actor.org_id,
            Notification.target_type == ROOM_EVENT_TARGET,
            Notification.kind.in_(("room.mentioned", "room.completed", "room.failed")),
            Notification.read_at.is_(None),
            Notification.created_at >= datetime.now(UTC) - RETENTION,
            RoomEvent.room_id == room.id,
        )
    )
    badges = await notice_links(db, actor, list(rows))
    running = False
    active = await db.scalars(
        select(RoomAssignment.id)
        .join(RoomRequest, RoomRequest.id == RoomAssignment.request_id)
        .where(
            RoomAssignment.room_id == room.id,
            RoomAssignment.is_current.is_(True),
            RoomAssignment.status == "running",
            RoomRequest.requester_user_id == actor.user_id,
            RoomRequest.member_period_id == scope.period_id,
        )
    )
    for attempt in active:
        try:
            await timeline_work_source(db, actor, room.id, attempt, authz, scope.policy)
            running = True
            break
        except AppError as exc:
            if exc.status not in (403, 404):
                raise
    return RoomActivity(
        unread=unread is not None,
        badge_count=len(badges),
        decisions=decisions.total,
        running=running,
    )


async def with_room_activity(
    db: AsyncSession,
    actor: OrgContext,
    authz: AuthzService,
    page: RoomPage,
    *,
    include_attention: bool,
) -> RoomPage:
    from app.services.room_metadata_reads import room_detail

    listed = {r.id: r for r in page.items}
    if page.pinned:
        listed.setdefault(page.pinned.id, page.pinned)
    # The list already authorized and published these rows in a batch. Empty rooms
    # need no recipient projections or individual OpenFGA requests.
    horizons = (
        dict(
            (
                await db.execute(
                    select(Room.id, Room.journal_seq).where(
                        Room.id.in_(listed),
                        Room.tenant_id == actor.tenant_id,
                        Room.org_id == actor.org_id,
                    )
                )
            )
            .tuples()
            .all()
        )
        if listed
        else {}
    )
    ids = list(horizons)
    if include_attention:
        candidates = await db.scalars(
            select(Room.id)
            .join(RoomRequest, RoomRequest.room_id == Room.id)
            .where(
                Room.org_id == actor.org_id,
                Room.tenant_id == actor.tenant_id,
                Room.archived_at.is_(None),
                RoomRequest.requester_user_id == actor.user_id,
            )
            .group_by(Room.id, Room.last_activity_at)
            .order_by(Room.last_activity_at.desc(), Room.id)
        )
        ids.extend(rid for rid in candidates if rid not in listed)
    approved: dict[UUID, RoomSummary] = {}
    attention = []
    for rid in ids:
        try:
            if rid in horizons and not horizons[rid]:
                approved[rid] = listed[rid].model_copy(update={"activity": RoomActivity()})
                continue
            room = await authorize_room(db, actor, rid, authz=authz)
            # A room with no events cannot contain an admitted request, read or mention.
            activity = (
                await _activity(db, actor, authz, room) if room.journal_seq else RoomActivity()
            )
            item = listed.get(rid)
            if item is None:
                if not activity.decisions:
                    continue
                detail = await room_detail(db, actor, room, authz)
                item = RoomSummary.model_validate(detail.model_dump())
            item = item.model_copy(update={"activity": activity})
            approved[rid] = item
            if rid not in listed:
                attention.append(item)
        except AppError as exc:
            if exc.status not in (403, 404):
                raise
    return RoomPage(
        items=[approved[r.id] for r in page.items if r.id in approved],
        pinned=approved.get(page.pinned.id) if page.pinned else None,
        has_more=page.has_more,
        attention=attention,
    )
