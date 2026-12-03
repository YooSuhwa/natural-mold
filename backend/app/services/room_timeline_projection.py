"""Project a Room journal at a fixed watermark for one currently authorized recipient."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass, field
from uuid import UUID

from sqlalchemy import ColumnElement, Select, and_, case, func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.agent_runtime.run_secrets import get_run_secrets
from app.authz.org_context import OrgContext
from app.authz.room_access import room_not_found
from app.models.room_journal import RoomEvent
from app.models.room_result import RoomAssignmentResult
from app.models.room_work import RoomAssignment, RoomMessage, RoomRequest
from app.schemas.room_authors import RoomRosterEntry
from app.schemas.room_timeline import (
    RoomTimelineAssignment,
    RoomTimelineItem,
    RoomTimelineMessage,
    RoomTimelineProgress,
)
from app.services.room_timeline_assignments import (
    project_assignment,
    project_current_wait,
    project_item,
    project_result,
)
from app.services.room_timeline_scope import RoomTimelineScope as TimelineScope
from app.services.room_timeline_scope import timeline_scope as timeline_scope

_MESSAGES = ("message.posted", "message.edited", "message.hidden", "message.deleted")
_ITEMS = (
    "approval.status",
    "wait.status",
    "file.published",
    "file.revoked",
    "supplement.review_required",
)
_SOURCES = (*_MESSAGES, *_ITEMS, "assignment.status", "result.published")

type Projected = (
    RoomTimelineMessage | RoomTimelineAssignment | RoomTimelineItem | RoomTimelineProgress
)
type Bundle = tuple[Projected, ...]


@dataclass(slots=True)
class TimelinePage:
    participants: list[RoomRosterEntry]
    messages: list[RoomTimelineMessage] = field(default_factory=list)
    assignments: list[RoomTimelineAssignment] = field(default_factory=list)
    items: list[RoomTimelineItem] = field(default_factory=list)
    progress: list[RoomTimelineProgress] = field(default_factory=list)
    message_positions: dict[UUID, int] = field(default_factory=dict)
    next_before: int | None = None
    next_after: int | None = None


def _scope_events(scope: TimelineScope) -> Select[tuple[RoomEvent]]:
    e, a, q = RoomEvent, RoomAssignment, RoomRequest
    sources = e.kind.in_(_SOURCES)
    if scope.assignment_id is not None:
        sources = or_(
            sources,
            and_(
                e.kind == "progress.updated",
                e.origin_kind == "progress",
                e.audience == "requester",
            ),
        )
    query = select(e).where(
        e.room_id == scope.room_id,
        e.org_id == scope.org_id,
        e.tenant_id == scope.tenant_id,
        sources,
        or_(
            and_(e.audience == "room", e.recipient_user_id.is_(None)),
            and_(
                e.audience == "requester",
                e.recipient_user_id == scope.user_id,
                select(q.id)
                .where(
                    q.id == e.request_id,
                    q.room_id == scope.room_id,
                    q.org_id == scope.org_id,
                    q.tenant_id == scope.tenant_id,
                    q.requester_user_id == scope.user_id,
                    q.member_period_id == scope.period_id,
                )
                .exists(),
            ),
        ),
    )
    if scope.thread_id is not None:
        messages = select(RoomMessage.id).where(
            RoomMessage.tenant_id == scope.tenant_id,
            RoomMessage.org_id == scope.org_id,
            RoomMessage.room_id == scope.room_id,
            RoomMessage.thread_id == scope.thread_id,
        )
        requests = select(q.id).where(
            q.tenant_id == scope.tenant_id,
            q.org_id == scope.org_id,
            q.room_id == scope.room_id,
            q.message_id.in_(messages),
        )
        query = query.where(
            or_(
                e.message_id.in_(messages),
                and_(e.kind.not_in(_MESSAGES), e.request_id.in_(requests)),
            )
        )
    if scope.assignment_id is not None:
        root = (
            select(q.message_id)
            .join(a, and_(a.request_id == q.id, a.room_id == q.room_id))
            .where(
                a.id == scope.assignment_id,
                a.room_id == scope.room_id,
                a.tenant_id == scope.tenant_id,
                a.org_id == scope.org_id,
                q.tenant_id == scope.tenant_id,
                q.org_id == scope.org_id,
            )
        )
        query = query.where(
            or_(
                e.assignment_id == scope.assignment_id,
                and_(e.kind.in_(_MESSAGES), e.message_id.in_(root)),
            )
        )
    return query


def _latest(
    scope: TimelineScope, through: int, subjects: ColumnElement[bool] | None = None
) -> Select[tuple[RoomEvent, int]]:
    """Rank before applying pagination so an old value cannot reappear on a later page."""
    e, r = RoomEvent, RoomAssignmentResult
    result_id = (
        select(r.id)
        .where(
            r.room_id == e.room_id,
            r.org_id == e.org_id,
            r.tenant_id == e.tenant_id,
            r.assignment_id == e.assignment_id,
            r.request_id == e.request_id,
            or_(
                and_(e.origin_kind == "run", r.run_id == e.origin_id),
                and_(e.origin_kind == "publication", r.approved_receipt_id == e.origin_id),
            ),
        )
        .correlate(e)
        .scalar_subquery()
    )
    kind = case(
        (e.kind.in_(_MESSAGES), "message"),
        (e.kind.in_(("file.published", "file.revoked")), "file"),
        else_=e.kind,
    )
    subject = case(
        (e.kind.in_(_MESSAGES), e.message_id),
        (e.kind == "assignment.status", e.assignment_id),
        (e.kind == "result.published", result_id),
        else_=e.origin_id,
    )
    partition = (kind, subject)
    # A later public copy enters shared history when it is published. Its earlier
    # private preview must not reveal relative activity through the position of that copy.
    public_start = func.min(case((e.audience == "room", e.seq))).over(partition_by=partition)
    first_seen = func.min(e.seq).over(partition_by=partition)
    source = _scope_events(scope).where(e.seq <= through)
    if subjects is not None:
        source = source.where(subjects)
    ranked = source.with_only_columns(
        e.id.label("event_id"),
        func.coalesce(public_start, first_seen).label("position"),
        func.row_number().over(partition_by=partition, order_by=e.seq.desc()).label("rank"),
    ).subquery()
    return (
        select(e, ranked.c.position)
        .join(ranked, e.id == ranked.c.event_id)
        .where(ranked.c.rank == 1)
    )


async def _bundle(
    db: AsyncSession, actor: OrgContext, scope: TimelineScope, event: RoomEvent
) -> Bundle:
    scope.require_actor(actor)
    if (event.tenant_id, event.org_id, event.room_id) != (
        scope.tenant_id,
        scope.org_id,
        scope.room_id,
    ):
        return ()
    if not (
        (event.audience == "room" and event.recipient_user_id is None)
        or (event.audience == "requester" and event.recipient_user_id == scope.user_id)
    ):
        return ()
    if event.kind in _MESSAGES:
        from app.services.room_timeline_messages import project_message

        message = await project_message(db, actor, scope, event)
        return (message,) if message is not None else ()
    if scope.assignment_id is not None and event.assignment_id != scope.assignment_id:
        return ()
    if event.kind == "progress.updated":
        if (
            scope.assignment_id is None
            or event.audience != "requester"
            or event.origin_kind != "progress"
            or event.request_id is None
            or event.origin_id == scope.assignment_id
        ):
            return ()
        from app.services.room_timeline_progress import project_room_progress

        progress = await project_room_progress(db, actor, scope, event)
        if progress is not None and (progress.id, progress.assignment_id, progress.version) == (
            event.origin_id,
            scope.assignment_id,
            event.object_version,
        ):
            return (progress,)
        return ()
    if event.kind == "assignment.status":
        assignment = await project_assignment(db, actor, scope, event)
        return (assignment,) if assignment is not None else ()
    if event.kind == "result.published":
        result = await project_result(db, actor, scope, event)
        if result:
            item, final = result
            return (item, final) if final else (item,)
    elif event.kind in _ITEMS:
        item = await project_item(db, actor, scope, event)
        if item is not None and (
            (item.can_decide and event.audience != "requester")
            or (
                (item.answer is not None or item.approval is not None)
                and (event.audience != "requester" or scope.assignment_id != item.assignment_id)
            )
        ):
            return ()
        return (item,) if item is not None else ()
    return ()


async def _page_bundle(
    db: AsyncSession, actor: OrgContext, scope: TimelineScope, event: RoomEvent
) -> Bundle:
    bundle = await _bundle(db, actor, scope, event)
    if bundle or event.kind != "assignment.status" or event.audience != "requester":
        return bundle
    # The viewer can still read a public work card after their private run grant has expired.
    e = RoomEvent
    public = await db.scalar(
        _scope_events(scope)
        .where(
            e.kind == event.kind,
            e.audience == "room",
            e.assignment_id == event.assignment_id,
            e.seq < event.seq,
        )
        .order_by(e.seq.desc())
        .limit(1)
    )
    return await _bundle(db, actor, scope, public) if public is not None else ()


async def _take(
    db: AsyncSession,
    actor: OrgContext,
    scope: TimelineScope,
    query: Select[tuple[RoomEvent, int]],
    count: int,
    *,
    ascending: bool = False,
) -> list[tuple[int, Bundle]]:
    from app.services.room_timeline_messages import (
        prepare_group_public_posts,
        render_group_public_post,
    )

    position = query.selected_columns.position
    order = position.asc() if ascending else position.desc()
    window = query
    visible: list[tuple[int, Bundle]] = []
    while len(visible) < count:
        rows = (await db.execute(window.order_by(order).limit(64))).tuples().all()
        # Do not verify sources beyond the requested page while looking past invisible rows.
        needed = count - len(visible)
        candidates = [event.id for event, _ in rows[:needed] if event.kind == "message.posted"]
        posts = (
            await prepare_group_public_posts(db, actor, scope, candidates)
            if len(candidates) > 1 and scope.assignment_id is None
            else {}
        )
        for event, offset in rows:
            if post := posts.get(event.id):
                message = await render_group_public_post(actor, scope, post)
                bundle: Bundle = (message,) if message is not None else ()
            else:
                bundle = await _page_bundle(db, actor, scope, event)
            if scope.thread_id is not None and any(
                isinstance(entry, RoomTimelineMessage) and entry.thread_id != scope.thread_id
                for entry in bundle
            ):
                continue
            if bundle:
                visible.append((offset, bundle))
                if len(visible) == count:
                    return visible
        if len(rows) < 64:
            break
        end = rows[-1][1]
        window = query.where(position > end if ascending else position < end)
    return visible


async def _seek(
    db: AsyncSession,
    actor: OrgContext,
    scope: TimelineScope,
    through: int,
    boundary: int,
    count: int,
    *,
    ascending: bool,
    public_kinds: tuple[str, ...] = (),
    joined: int = 0,
    observed: list[list[int]] | None = None,
) -> list[tuple[int, Bundle]]:
    """Seek by journal position, then rank every revision of just the candidate subjects.

    The earliest visible event (or earliest public copy) is itself a journal row. Taking
    a bounded keyset of these possible anchors keeps edits outside the window in scope
    without ranking every message in the room.
    """
    e = RoomEvent
    anchors = _scope_events(scope).where(e.seq <= through, e.seq > joined)
    if public_kinds:
        anchors = anchors.where(e.audience == "room", e.kind.in_(public_kinds))
    for start, end in observed or []:
        anchors = anchors.where(or_(e.seq <= start, e.seq > end))
    selected: list[tuple[int, Bundle]] = []
    while len(selected) < count:
        side = e.seq > boundary if ascending else e.seq < boundary
        batch = (
            anchors.where(side)
            .with_only_columns(e.seq, e.kind, e.message_id, e.assignment_id, e.origin_id)
            .order_by(e.seq.asc() if ascending else e.seq.desc())
            .limit(64)
            .cte("candidate_anchors")
        )
        work = ("assignment.status", "result.published")
        subject = or_(
            and_(
                e.kind.in_(_MESSAGES),
                e.message_id.in_(select(batch.c.message_id).where(batch.c.kind.in_(_MESSAGES))),
            ),
            and_(
                e.kind.in_(work),
                e.assignment_id.in_(select(batch.c.assignment_id).where(batch.c.kind.in_(work))),
            ),
            and_(
                e.kind.not_in((*work, *_MESSAGES)),
                e.origin_id.in_(
                    select(batch.c.origin_id).where(batch.c.kind.not_in((*work, *_MESSAGES)))
                ),
            ),
        )
        query = _latest(scope, through, subject)
        query = query.where(query.selected_columns.position.in_(select(batch.c.seq)))
        if public_kinds:
            query = query.where(e.audience == "room", e.kind.in_(public_kinds))
        selected.extend(
            await _take(db, actor, scope, query, count - len(selected), ascending=ascending)
        )
        remaining = through - boundary if ascending else boundary - joined - 1
        if len(selected) == count or remaining <= 64:
            break
        size, edge = (
            await db.execute(
                select(func.count(), func.max(batch.c.seq) if ascending else func.min(batch.c.seq))
            )
        ).one()
        if size < 64 or edge is None:
            break
        boundary = edge
    return selected


def _page(
    scope: TimelineScope, rows: list[tuple[int, Bundle]], *, next_before: int | None
) -> TimelinePage:
    page = TimelinePage(scope.directory.roster, next_before=next_before)
    for position, bundle in sorted(rows, key=lambda entry: entry[0]):
        for item in bundle:
            if isinstance(item, RoomTimelineMessage):
                page.messages.append(item)
                page.message_positions[item.id] = position
            elif isinstance(item, RoomTimelineAssignment):
                page.assignments.append(item)
            elif isinstance(item, RoomTimelineProgress):
                page.progress.append(item)
            else:
                page.items.append(item)
    return page


def is_unread_candidate(message: RoomTimelineMessage) -> bool:
    return message.state in ("posted", "edited") and not message.author.is_self


async def follows_read_thread(
    db: AsyncSession, actor: OrgContext, scope: TimelineScope, *, through: int, joined: int
) -> bool:
    root = scope.thread_id
    if root is None:
        return True
    q = RoomRequest
    requested = await db.scalar(
        select(q.id)
        .where(
            q.room_id == scope.room_id,
            q.tenant_id == scope.tenant_id,
            q.org_id == scope.org_id,
            q.message_id == root,
            q.requester_user_id == scope.user_id,
            q.member_period_id == scope.period_id,
        )
        .limit(1)
    )
    if requested is not None:
        return True
    before = through + 1
    while before > joined:
        rows = await _seek(
            db,
            actor,
            scope,
            through,
            before,
            16,
            ascending=False,
            public_kinds=_MESSAGES,
            joined=joined,
        )
        for _, bundle in rows:
            for row in bundle:
                if (
                    isinstance(row, RoomTimelineMessage)
                    and row.state in ("posted", "edited")
                    and (
                        (row.author.is_self and row.reply_to_id is not None)
                        or any(
                            person.kind == "user" and person.id == actor.user_id
                            for person in row.mentions
                        )
                    )
                ):
                    return True
        if len(rows) < 16:
            return False
        before = rows[-1][0]
    return False


async def adjacent_read_candidate(
    db: AsyncSession,
    actor: OrgContext,
    scope: TimelineScope,
    *,
    through: int,
    boundary: int,
    joined: int,
    forward: bool,
    observed: list[list[int]] | None = None,
) -> tuple[int, UUID] | None:
    """Return the closest permitted incoming message on the requested side."""
    while True:
        rows = await _seek(
            db,
            actor,
            scope,
            through,
            boundary,
            16,
            ascending=forward,
            public_kinds=(*_MESSAGES, "result.published"),
            joined=joined,
            observed=observed,
        )
        for offset, bundle in rows:
            for item in bundle:
                if isinstance(item, RoomTimelineMessage) and is_unread_candidate(item):
                    return offset, item.id
        if len(rows) < 16:
            return None
        boundary = rows[-1][0]


async def project_timeline_page(
    db: AsyncSession,
    actor: OrgContext,
    scope: TimelineScope,
    *,
    through: int,
    before: int | None = None,
    after: int | None = None,
    limit: int = 50,
) -> TimelinePage:
    scope.require_actor(actor)
    if not 1 <= limit <= 100:
        raise ValueError("Room timeline limit outside 1..100")
    ascending = after is not None
    boundary = after if after is not None else (before if before is not None else through + 1)
    rows = await _seek(db, actor, scope, through, boundary, limit + 1, ascending=ascending)
    has_more = len(rows) > limit
    rows = rows[:limit]
    earlier = bool(rows) and (ascending or has_more)
    later = bool(rows) and (before is not None or (ascending and has_more))
    page = _page(scope, rows, next_before=min(offset for offset, _ in rows) if earlier else None)
    page.next_after = max(offset for offset, _ in rows) if later else None
    if scope.assignment_id is None or before is not None or after is not None:
        return page
    query = _latest(scope, through)
    if not page.assignments:
        work = await _take(db, actor, scope, query.where(RoomEvent.kind == "assignment.status"), 1)
        if not work:
            # A detail snapshot requires a journaled work status within its own watermark.
            raise room_not_found()
        page.assignments.extend(_page(scope, work, next_before=None).assignments)
    if page.assignments[0].status == "running" and not page.progress:
        latest = await _take(db, actor, scope, query.where(RoomEvent.kind == "progress.updated"), 1)
        page.progress.extend(_page(scope, latest, next_before=None).progress)
    if not any(item.answer or item.approval for item in page.items):
        wait = await project_current_wait(db, actor, scope, through=through)
        if wait is not None and all(item.id != wait.id for item in page.items):
            page.items.append(wait)
    return page


async def project_around(
    db: AsyncSession,
    actor: OrgContext,
    scope: TimelineScope,
    *,
    through: int,
    message_id: UUID,
    limit: int = 50,
) -> TimelinePage:
    scope.require_actor(actor)
    if not 1 <= limit <= 100:
        raise ValueError("Room timeline limit outside 1..100")
    r, e = RoomAssignmentResult, RoomEvent
    result = (
        await db.execute(
            select(r.assignment_id, r.run_id, r.approved_receipt_id).where(
                r.id == message_id,
                r.room_id == scope.room_id,
                r.org_id == scope.org_id,
                r.tenant_id == scope.tenant_id,
            )
        )
    ).one_or_none()
    subject = and_(e.kind.in_(_MESSAGES), e.message_id == message_id)
    if result:
        subject = or_(
            subject,
            and_(
                e.kind == "result.published",
                e.assignment_id == result.assignment_id,
                or_(
                    and_(e.origin_kind == "run", e.origin_id == result.run_id),
                    and_(e.origin_kind == "publication", e.origin_id == result.approved_receipt_id),
                ),
            ),
        )
    candidates = _latest(scope, through, subject)
    target = await _take(
        db, actor, scope, candidates.where(or_(e.kind.in_(_MESSAGES), e.audience == "room")), 1
    )
    if not target or not any(
        isinstance(i, RoomTimelineMessage) and i.id == message_id for i in target[0][1]
    ):
        raise room_not_found()
    position = target[0][0]
    older = await _seek(db, actor, scope, through, position, limit, ascending=False)
    newer = await _seek(db, actor, scope, through, position, limit, ascending=True)
    old_count = min(len(older), max(limit // 2, limit - 1 - len(newer)))
    rows = older[:old_count] + target + newer[: limit - 1 - old_count]
    page = _page(
        scope, rows, next_before=min(p for p, _ in rows) if len(older) > old_count else None
    )
    if len(newer) > limit - 1 - old_count:
        page.next_after = max(p for p, _ in rows)
    return page


async def project_room_event(
    db: AsyncSession, actor: OrgContext, scope: TimelineScope, event: RoomEvent
) -> list[dict[str, object]]:
    return _domain_frames(scope, event.kind, await _bundle(db, actor, scope, event))


def _domain_frames(
    scope: TimelineScope, event_kind: str, bundle: Bundle
) -> list[dict[str, object]]:
    base = {
        "version": 1,
        "roomId": str(scope.room_id),
        "assignmentId": str(scope.assignment_id) if scope.assignment_id else None,
    }
    frames: list[dict[str, object]] = []
    for entry in bundle:
        dto = entry.model_dump(mode="json", by_alias=True, exclude_none=True)
        if isinstance(entry, RoomTimelineAssignment | RoomTimelineProgress):
            frames.append(
                {
                    "type": "ACTIVITY_SNAPSHOT",
                    "messageId": str(entry.id),
                    "activityType": (
                        "moldy.room.progress"
                        if isinstance(entry, RoomTimelineProgress)
                        else "moldy.room.assignment"
                    ),
                    "content": dto,
                }
            )
        elif isinstance(entry, RoomTimelineItem):
            frames.append(
                {"type": "CUSTOM", "name": "moldy.room.item", "value": {**base, "item": dto}}
            )
        else:
            frames.append(
                {"type": "CUSTOM", "name": "moldy.room.message", "value": {**base, "message": dto}}
            )
            if entry.body and entry.state in ("posted", "edited"):
                message_id = str(entry.id)
                role = "assistant" if event_kind == "result.published" else "user"
                frames.extend(
                    (
                        {"type": "TEXT_MESSAGE_START", "messageId": message_id, "role": role},
                        {
                            "type": "TEXT_MESSAGE_CONTENT",
                            "messageId": message_id,
                            "delta": entry.body,
                        },
                        {"type": "TEXT_MESSAGE_END", "messageId": message_id},
                    )
                )
    return frames


async def project_common_public_posts(
    db: AsyncSession,
    events: Sequence[RoomEvent],
    viewers: Sequence[tuple[OrgContext, TimelineScope]],
) -> dict[UUID, list[list[dict[str, object]]]]:
    """Share one in-flight signed source lookup, never a cross-viewer frame or body cache.

    Every viewer has passed fresh audience admission before grouping. The transport
    must exclude producers carrying run-specific secrets before coalescing their tasks.
    A missing key goes through the ordinary per-viewer reader. Empty frame lists
    represent recipients to whom this event cannot be shown.
    """
    from app.services.room_timeline_messages import (
        prepare_group_public_posts,
        render_group_public_post,
    )

    if not viewers or not events or get_run_secrets():
        return {}
    summary = next(
        ((actor, scope) for actor, scope in viewers if scope.assignment_id is None), None
    )
    if summary is None:
        return {}
    actor, scope = summary
    room = scope.tenant_id, scope.org_id, scope.room_id
    for recipient, access in viewers:
        access.require_actor(recipient)
        if (
            access.tenant_id,
            access.org_id,
            access.room_id,
        ) != room or access.visibility_version != scope.visibility_version:
            return {}
    plain = [
        event
        for event in events
        if (
            (event.tenant_id, event.org_id, event.room_id) == room
            and event.kind == "message.posted"
            and event.origin_kind == "command"
            and event.audience == "room"
            and event.recipient_user_id is None
            and event.message_id is not None
            and event.message_version == event.object_version == 1
            and event.ordinal == event.frame == 0
            and event.assignment_id is None
            and event.request_id is None
        )
    ]
    posts = await prepare_group_public_posts(db, actor, scope, [event.id for event in plain])
    result: dict[UUID, list[list[dict[str, object]]]] = {}
    for event in plain:
        post = posts.get(event.id)
        if post is None or (post.receipt_id, post.sequence, post.message_id) != (
            event.origin_id,
            event.seq,
            event.message_id,
        ):
            continue
        frames = []
        # Tabs of one recipient can request the same immutable post concurrently.
        # The digest binds membership, permissions, policy semantics and author visibility.
        # Keep this reuse inside one admitted event. Each tab seals its own cursor and
        # rechecks its own live subscription before writing every frame.
        tab_frames: dict[tuple[OrgContext, str], list[dict[str, object]]] = {}
        for recipient, access in viewers:
            tab = (recipient, access.visibility_digest)
            if access.policy.mode == "off" and tab in tab_frames:
                frames.append(tab_frames[tab])
                continue
            message = await render_group_public_post(recipient, access, post)
            rendered = _domain_frames(access, event.kind, (message,)) if message else []
            frames.append(rendered)
            if access.policy.mode == "off":
                tab_frames[tab] = rendered
        result[event.id] = frames
    return result
