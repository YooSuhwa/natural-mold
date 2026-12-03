"""Issue and re-check notification targets against the recipient's current membership period."""

from uuid import UUID, uuid5

from sqlalchemy import ColumnElement, and_, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.authz.org_context import OrgContext
from app.authz.room_membership import active_room_periods
from app.exceptions import AppError
from app.models.notification import ROOM_NOTICE_KINDS, Notification
from app.models.room import RoomMemberPeriod
from app.models.room_journal import RoomEvent
from app.services.room_timeline_messages import mentioned_message_thread
from app.services.room_timeline_scope import RoomTimelineScope, timeline_scope

ROOM_EVENT_TARGET = "room_event"
MENTION = "room.mentioned"


async def notify_mentions(
    db: AsyncSession, actor: OrgContext, event: RoomEvent, people: list[UUID]
) -> None:
    recipients = set(people) - {actor.user_id}
    if not recipients or event.kind != "message.posted" or event.audience != "room":
        return
    periods = await db.execute(
        active_room_periods(actor.tenant_id, actor.org_id, event.room_id, event.created_at).where(
            RoomMemberPeriod.user_id.in_(recipients),
            RoomMemberPeriod.confirmed_sources.is_not(None),
            RoomMemberPeriod.joined_seq < event.seq,
        )
    )
    for period_id, user_id, _ in periods:
        db.add(
            Notification(
                id=uuid5(event.id, f"{MENTION}:{user_id}"),
                kind=MENTION,
                org_id=actor.org_id,
                tenant_id=actor.tenant_id,
                user_id=user_id,
                target_type=ROOM_EVENT_TARGET,
                target_id=event.id,
                actor_id=None,
                payload={"period": str(period_id)},
            )
        )


async def notice_links(
    db: AsyncSession,
    ctx: OrgContext,
    rows: list[Notification],
) -> dict[UUID, str]:
    candidates = [
        row
        for row in rows
        if row.target_type == ROOM_EVENT_TARGET
        and row.kind in ROOM_NOTICE_KINDS
        and row.tenant_id == ctx.tenant_id
        and row.user_id == ctx.user_id
    ]
    if not candidates:
        return {}
    events = {
        e.id: e
        for e in await db.scalars(
            select(RoomEvent).where(
                RoomEvent.id.in_([n.target_id for n in candidates]),
                RoomEvent.tenant_id == ctx.tenant_id,
            )
        )
    }
    scopes: dict[tuple[UUID, UUID], RoomTimelineScope] = {}
    links = {}
    for row in candidates:
        event = events.get(row.target_id) if row.target_id else None
        if (
            event is None
            or event.org_id != row.org_id
            or row.id != uuid5(event.id, f"{row.kind}:{ctx.user_id}")
        ):
            continue
        actor = OrgContext(tenant_id=ctx.tenant_id, org_id=event.org_id, user_id=ctx.user_id)
        key = event.org_id, event.room_id
        try:
            scope = scopes.get(key)
            if scope is None:
                scope = await timeline_scope(db, actor, room_id=event.room_id)
                scopes[key] = scope
            if row.payload.get("period") != str(scope.period_id):
                continue
            if (
                row.kind == MENTION
                and event.kind == "message.posted"
                and event.message_id
                and event.audience == "room"
            ):
                thread = await mentioned_message_thread(db, scope, event.message_id)
                if thread:
                    # This hint is rebuilt from the checked message. The page authorizes it again.
                    links[row.id] = (
                        f"/projects/{event.room_id}?thread={thread}&msg={event.message_id}&notice={row.id}"
                    )
        except AppError as error:
            if error.status not in (403, 404, 409, 422, 503):
                raise
    return links


async def readable_room_events(
    db: AsyncSession, ctx: OrgContext, scope: ColumnElement[bool]
) -> ColumnElement[bool]:
    ordinary = and_(
        Notification.target_type.is_distinct_from(ROOM_EVENT_TARGET),
        Notification.kind.not_in(ROOM_NOTICE_KINDS),
    )
    candidates = list(
        await db.scalars(
            select(Notification).where(
                scope,
                Notification.target_type == ROOM_EVENT_TARGET,
                Notification.kind.in_(ROOM_NOTICE_KINDS),
            )
        )
    )
    allowed = await notice_links(db, ctx, candidates)
    return or_(ordinary, Notification.id.in_(allowed)) if allowed else ordinary
