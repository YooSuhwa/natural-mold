"""Issue and re-check notification targets against the recipient's current membership period."""

from uuid import UUID, uuid5

from sqlalchemy import ColumnElement, and_, or_, select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.dialects.sqlite import insert as sqlite_insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.authz.org_context import OrgContext
from app.authz.room_membership import active_room_periods
from app.exceptions import AppError
from app.models.notification import ROOM_NOTICE_KINDS, Notification
from app.models.room import RoomMemberPeriod
from app.models.room_journal import RoomEvent
from app.models.room_work import RoomRequest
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
        await issue_room_notice(db, event, MENTION, user_id, period_id)


def _notice_id(event_id: UUID, kind: str, user_id: UUID, proposal: UUID | None = None) -> UUID:
    suffix = f":{proposal}" if proposal else ""
    return uuid5(event_id, f"{kind}:{user_id}{suffix}")


async def notify_work_proposal(db: AsyncSession, proposal_id: UUID, request: RoomRequest) -> None:
    event = await db.scalar(
        select(RoomEvent).where(
            RoomEvent.tenant_id == request.tenant_id,
            RoomEvent.org_id == request.org_id,
            RoomEvent.room_id == request.room_id,
            RoomEvent.request_id == request.id,
            RoomEvent.message_id == request.message_id,
            RoomEvent.message_version == 1,
            RoomEvent.kind == "message.posted",
            RoomEvent.origin_kind == "command",
        )
    )
    if event is not None:
        await issue_room_notice(
            db,
            event,
            "room.proposal",
            request.requester_user_id,
            request.member_period_id,
            proposal_id,
        )


async def issue_room_notice(
    db: AsyncSession,
    event: RoomEvent,
    kind: str,
    user_id: UUID,
    period_id: UUID,
    proposal: UUID | None = None,
) -> None:
    insert = pg_insert if db.get_bind().dialect.name == "postgresql" else sqlite_insert
    await db.execute(
        insert(Notification)
        .values(
            id=_notice_id(event.id, kind, user_id, proposal),
            kind=kind,
            tenant_id=event.tenant_id,
            org_id=event.org_id,
            user_id=user_id,
            target_type=ROOM_EVENT_TARGET,
            target_id=event.id,
            payload={"period": str(period_id), **({"proposal": str(proposal)} if proposal else {})},
        )
        .on_conflict_do_nothing(index_elements=["id"])
    )


async def _work_link(
    db: AsyncSession,
    actor: OrgContext,
    scope: RoomTimelineScope,
    row: Notification,
    event: RoomEvent,
) -> str | None:
    from app.services.room_timeline_work_scope import (
        assignment_detail_authority,
        timeline_work_source,
    )

    if (
        not event.assignment_id
        or event.audience != "requester"
        or event.recipient_user_id != actor.user_id
    ):
        return None
    source = await timeline_work_source(
        db, actor, event.room_id, event.assignment_id, scope.authz, scope.policy
    )
    if source.period_id != scope.period_id or source.request.id != event.request_id:
        return None
    await assignment_detail_authority(
        db, actor, source.attempt, source.request, scope.period_id, scope.authz
    )
    if row.kind in ("room.completed", "room.failed"):
        if (
            event.kind != "assignment.status"
            or event.status != source.attempt.status
            or row.kind != f"room.{event.status}"
        ):
            return None
        item = event.assignment_id
    elif row.kind in ("room.question", "room.connection"):
        from app.services.room_journal import journal_watermark
        from app.services.room_timeline_assignments import project_current_wait

        if (
            event.kind != "wait.status"
            or event.status != "pending"
            or row.kind != f"room.{event.wait_reason}"
        ):
            return None
        private = await timeline_scope(
            db, actor, room_id=event.room_id, assignment_id=event.assignment_id, authz=scope.authz
        )
        horizon = await journal_watermark(db, actor, room_id=event.room_id)
        wait = await project_current_wait(db, actor, private, through=horizon)
        if wait is None or wait.id != event.origin_id or not wait.can_decide:
            return None
        item = wait.id
    else:
        return None
    return (
        f"/projects/{event.room_id}?thread={source.message.thread_id}&msg={source.message.id}"
        f"&panel=assignment:{event.assignment_id}&item={item}&notice={row.id}"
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
        proposal_id = None
        if row.kind == "room.proposal":
            try:
                proposal_id = UUID(str(row.payload.get("proposal")))
            except ValueError:
                continue
        if (
            event is None
            or event.org_id != row.org_id
            or row.id != _notice_id(event.id, row.kind, ctx.user_id, proposal_id)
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
            elif proposal_id and event.kind == "message.posted":
                from app.services.room_work_items import work_items

                page = await work_items(db, actor, scope, "decisions", 0, 1, proposal_id)
                if page.items and page.items[0].message_id == event.message_id:
                    links[row.id] = (
                        f"/projects/{event.room_id}?panel=work&msg={event.message_id}"
                        f"&item={proposal_id}&notice={row.id}"
                    )
            elif destination := await _work_link(db, actor, scope, row, event):
                links[row.id] = destination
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
