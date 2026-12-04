"""Issue opaque per-page evidence and merge observed runs in the recipient's current scope."""

from datetime import UTC, datetime, timedelta
from uuid import UUID

from sqlalchemy import Select, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.authz.org_context import OrgContext
from app.authz.room_access import room_not_found
from app.models.room import RoomMemberPeriod
from app.models.room_read import RoomReadPosition
from app.schemas.room_timeline import RoomReadReport, RoomReadWindow
from app.security.room_timeline_cursor import (
    TimelinePosition,
    open_position,
    seal_position,
    snapshot_required,
)
from app.services.room_journal import snapshot_journal
from app.services.room_timeline_messages import visible_thread_root
from app.services.room_timeline_projection import (
    TimelinePage,
    TimelineScope,
    adjacent_read_candidate,
    follows_read_thread,
    is_unread_candidate,
    timeline_scope,
)


def _period(scope: TimelineScope) -> Select[tuple[RoomMemberPeriod]]:
    p = RoomMemberPeriod
    return select(p).where(
        p.id == scope.period_id,
        p.room_id == scope.room_id,
        p.user_id == scope.user_id,
        p.org_id == scope.org_id,
        p.tenant_id == scope.tenant_id,
        p.ended_at.is_(None),
    )


def _row_binding(scope: TimelineScope, token: str, message_id: UUID) -> str:
    return f"{scope.visibility_digest}/{token}/{message_id}"


async def issue_read_window(
    db: AsyncSession, actor: OrgContext, scope: TimelineScope, page: TimelinePage, through: int
) -> RoomReadWindow | None:
    period = await db.scalar(_period(scope))
    if period is None:
        raise room_not_found()
    joined = period.joined_seq
    if not await follows_read_thread(db, actor, scope, through=through, joined=joined):
        return None
    token = seal_position(
        actor,
        scope.room_id,
        None,
        scope.visibility_digest,
        "read_window",
        TimelinePosition(through, through),
    )
    rows: dict[UUID, str] = {}
    previous = None
    for message in page.messages:
        position = page.message_positions[message.id]
        if position <= joined or not is_unread_candidate(message):
            continue
        if previous is None:
            candidate = await adjacent_read_candidate(
                db, actor, scope, through=through, boundary=position, joined=joined, forward=False
            )
            previous = candidate[0] if candidate else joined
        rows[message.id] = seal_position(
            actor,
            scope.room_id,
            None,
            _row_binding(scope, token, message.id),
            "read_row",
            TimelinePosition(position, previous),
        )
        previous = position
    return RoomReadWindow(token=token, rows=rows)


def _position(scope: TimelineScope) -> Select[tuple[RoomReadPosition]]:
    p = RoomReadPosition
    return select(p).where(
        p.period_id == scope.period_id,
        p.tenant_id == scope.tenant_id,
        p.org_id == scope.org_id,
        p.room_id == scope.room_id,
        p.thread_id == scope.thread_id,
    )


async def first_unread_message(
    db: AsyncSession, actor: OrgContext, scope: TimelineScope, through: int
) -> UUID | None:
    period = await db.scalar(_period(scope))
    if period is None:
        raise room_not_found()
    joined = period.joined_seq
    if not await follows_read_thread(db, actor, scope, through=through, joined=joined):
        return None
    read = await db.scalar(_position(scope))
    boundary, observed = joined, []
    if read and read.visibility_digest == scope.visibility_digest:
        boundary = max(joined, read.last_read_seq)
        if read.pending_until and read.pending_until.replace(tzinfo=UTC) > datetime.now(UTC):
            observed = read.pending
    if boundary >= through:
        return None
    candidate = await adjacent_read_candidate(
        db,
        actor,
        scope,
        through=through,
        boundary=boundary,
        joined=joined,
        forward=True,
        observed=observed,
    )
    return candidate[1] if candidate else None


def merge_observations(frontier: int, intervals: list[list[int]]) -> tuple[int, list[list[int]]]:
    # Each range is (previous eligible position, last observed position].
    pending: list[list[int]] = []
    for start, end in sorted(intervals):
        if start <= frontier:
            frontier = max(frontier, end)
        elif pending and start <= pending[-1][1]:
            pending[-1][1] = max(pending[-1][1], end)
        else:
            pending.append([start, end])
    return frontier, pending


async def record_room_read(
    db: AsyncSession, actor: OrgContext, room_id: UUID, report: RoomReadReport
) -> None:
    now = datetime.now(UTC)
    async with snapshot_journal(db, actor, room_id=room_id) as horizon:
        scope = await timeline_scope(db, actor, room_id=room_id, thread_id=report.thread_id)
        if scope.thread_id is not None and not await visible_thread_root(
            db, scope, scope.thread_id
        ):
            raise room_not_found()
        # Serialize all tabs for this period, including the first INSERT for a new scope.
        period = await db.scalar(_period(scope).with_for_update())
        if period is None or (
            period.valid_until is not None and period.valid_until.replace(tzinfo=UTC) <= now
        ):
            raise room_not_found()
        window = open_position(
            report.window, actor, room_id, None, scope.visibility_digest, "read_window"
        )
        if window.through > horizon or not await follows_read_thread(
            db, actor, scope, through=window.through, joined=period.joined_seq
        ):
            raise snapshot_required()
        ranges: list[list[int]] = []
        for observed in report.observed:
            row = open_position(
                observed.proof,
                actor,
                room_id,
                None,
                _row_binding(scope, report.window, observed.message_id),
                "read_row",
            )
            if not period.joined_seq <= row.position < row.through <= window.through:
                raise snapshot_required()
            ranges.append([row.position, row.through])
        if report.mark_all:
            ranges.append([period.joined_seq, window.through])
        read = await db.scalar(_position(scope))
        if read is None:
            read = RoomReadPosition(
                tenant_id=actor.tenant_id,
                org_id=actor.org_id,
                room_id=room_id,
                period_id=period.id,
                thread_id=report.thread_id,
            )
            db.add(read)
        frontier = period.joined_seq
        if read.visibility_digest == scope.visibility_digest:
            frontier = max(frontier, read.last_read_seq)
            if read.pending_until and read.pending_until.replace(tzinfo=UTC) > now:
                ranges += read.pending
        read.last_read_seq, read.pending = merge_observations(frontier, ranges)
        read.visibility_digest = scope.visibility_digest
        read.pending_until = now + timedelta(days=1) if read.pending else None
        await db.flush()
