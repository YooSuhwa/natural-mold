"""Publish committed Room work transitions without locking a room under its worker's run."""

import logging
from dataclasses import dataclass
from datetime import UTC, datetime
from uuid import UUID

from sqlalchemy import and_, case, delete, or_, select, text
from sqlalchemy.ext.asyncio import AsyncSession

from app.authz.org_administrators import active_org_user_ids
from app.authz.org_context import OrgContext
from app.authz.organization_execution_gateway import room_command_held
from app.conversation_gate.room_message_source import verify_room_message_version
from app.database import is_postgres, platform_session, tenant_session
from app.exceptions import AppError
from app.models.room import Room, RoomMemberPeriod
from app.models.room_assignment_status import RoomAssignmentStatusOutbox
from app.models.room_journal import RoomCommandReceipt, RoomEvent, RoomMessageVersion
from app.models.room_peer_delegation import RoomPeerDelegation
from app.models.room_supplement import RoomSupplement
from app.models.room_work import RoomAssignment, RoomMessage, RoomRequest
from app.services.room_followup_review import pending_reviews, project_followup_reviews
from app.services.room_journal import append_event, lock_journal_writer
from app.services.room_wait_event_source import append_wait_event

logger = logging.getLogger(__name__)
_BATCH = 64
_ROOMS = 16
_scan_after: UUID | None = None


@dataclass(frozen=True, slots=True)
class StatusAnchor:
    audience: str
    recipient_user_id: UUID | None
    requester_user_id: UUID
    policy_version: str
    member_period_id: UUID
    private_period_active: bool


async def _anchor(
    db: AsyncSession, source: RoomAssignmentStatusOutbox, *, receipt_id: UUID | None = None
) -> StatusAnchor | None:
    a, r, v, c, e, p = (
        RoomAssignment,
        RoomRequest,
        RoomMessageVersion,
        RoomCommandReceipt,
        RoomEvent,
        RoomMemberPeriod,
    )
    now = datetime.now(UTC)
    statement = (
        select(
            case(
                (
                    select(RoomPeerDelegation.id)
                    .where(RoomPeerDelegation.child_task_id == a.task_id)
                    .exists(),
                    "requester",
                ),
                else_=e.audience,
            ),
            e.recipient_user_id,
            r.requester_user_id,
            e.policy_version,
            p.id,
            and_(
                p.joined_at <= now,
                p.ended_at.is_(None),
                or_(p.valid_until.is_(None), p.valid_until > now),
            ),
        )
        .select_from(a)
        .join(r, r.id == a.request_id)
        .join(v, and_(v.message_id == r.message_id, v.version == 1, v.state == "posted"))
        .join(
            c,
            and_(
                c.id == v.receipt_id,
                c.operation == "room_post",
                c.actor_user_id == r.requester_user_id,
                c.member_period_id == r.member_period_id,
            ),
        )
        .join(
            e,
            and_(
                e.origin_kind == "command",
                e.origin_id == c.id,
                e.kind == "message.posted",
                e.message_id == v.message_id,
                e.message_version == v.version,
            ),
        )
        .join(p, and_(p.id == c.member_period_id, p.user_id == r.requester_user_id))
        .where(
            a.id == source.assignment_id,
            a.attempt_no == source.attempt_no,
            r.id == source.request_id,
            e.request_id == r.id,
            or_(e.audience == "room", e.recipient_user_id == r.requester_user_id),
            *(model.tenant_id == source.tenant_id for model in (a, r, v, c, e, p)),
            *(model.org_id == source.org_id for model in (a, r, v, c, e, p)),
            *(model.room_id == source.room_id for model in (a, r, v, c, e, p)),
        )
    )
    if receipt_id is not None:
        statement = statement.where(c.id == receipt_id)
    row = (await db.execute(statement)).tuples().one_or_none()
    return StatusAnchor(*row) if row is not None else None


async def _append_status(
    db: AsyncSession,
    actor: OrgContext,
    row: RoomAssignmentStatusOutbox,
    anchor: StatusAnchor,
    *,
    private: bool,
) -> None:
    event = await append_event(
        db,
        actor,
        room_id=row.room_id,
        origin_kind="assignment",
        origin_id=row.assignment_id,
        ordinal=row.seq,
        frame=int(private),
        kind="assignment.status",
        audience="requester" if private else "room",
        recipient_user_id=anchor.requester_user_id if private else None,
        policy_version=anchor.policy_version,
        request_id=row.request_id,
        assignment_id=row.assignment_id,
        status=row.status,
        attempt_no=row.attempt_no,
        wait_reason=row.wait_reason if private else None,
        is_current=row.is_current,
    )
    if private and row.is_current and row.coarse_changed and row.status in {"completed", "failed"}:
        from app.services.room_notifications import issue_room_notice

        await issue_room_notice(
            db, event, f"room.{row.status}", anchor.requester_user_id, anchor.member_period_id
        )


async def _publish_assignment_status(
    db: AsyncSession,
    actor: OrgContext,
    row: RoomAssignmentStatusOutbox,
    anchor: StatusAnchor,
) -> None:
    if anchor.audience == "room" and row.coarse_changed:
        await _append_status(db, actor, row, anchor, private=False)
    if anchor.private_period_active:
        await _append_status(db, actor, row, anchor, private=True)


async def queue_requester_updates(
    db: AsyncSession, actor: OrgContext, room_id: UUID, request_id: UUID, attempts: list[UUID]
) -> None:
    """Refresh settled cards after a plan transition or a late result preview."""
    if not attempts:
        return
    # Serialize the immutable source with changes to is_current. Ongoing work
    # will publish its own terminal transition through the assignment trigger.
    current = select(RoomAssignment).where(
        RoomAssignment.tenant_id == actor.tenant_id,
        RoomAssignment.org_id == actor.org_id,
        RoomAssignment.room_id == room_id,
        RoomAssignment.request_id == request_id,
        RoomAssignment.id.in_(attempts),
        RoomAssignment.is_current,
        RoomAssignment.status.in_(("completed", "failed", "canceled", "rejected")),
    )
    if room_command_held(db, room_id, tenant_id=actor.tenant_id, org_id=actor.org_id):
        # A pending terminal transition will project the current controls after
        # this writer commits. Only rely on it while serialized with the drain.
        source = RoomAssignmentStatusOutbox
        current = current.where(
            ~select(source.seq)
            .where(
                source.tenant_id == actor.tenant_id,
                source.org_id == actor.org_id,
                source.room_id == room_id,
                source.request_id == request_id,
                source.assignment_id == RoomAssignment.id,
                source.attempt_no == RoomAssignment.attempt_no,
                source.origin_kind == "assignment",
                source.is_current,
                source.status == RoomAssignment.status,
            )
            .exists()
        )
    rows = await db.scalars(
        current.order_by(RoomAssignment.id)
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    for row in rows:
        # Only the requester sees plan progress and preview controls. Do not announce another
        # completion to the Room or issue a second notification.
        db.add(
            RoomAssignmentStatusOutbox(
                tenant_id=row.tenant_id,
                org_id=row.org_id,
                room_id=row.room_id,
                request_id=row.request_id,
                assignment_id=row.id,
                attempt_no=row.attempt_no,
                is_current=row.is_current,
                status=row.status,
                wait_reason=None,
                origin_kind="assignment",
                origin_id=row.id,
                coarse_changed=False,
            )
        )


def _initial_status_unavailable() -> AppError:
    return AppError("ROOM_INITIAL_STATUS_UNAVAILABLE", "작업 접수 상태를 확인할 수 없습니다.", 503)


async def project_initial_room_statuses(
    db: AsyncSession,
    actor: OrgContext,
    receipt: RoomCommandReceipt,
) -> None:
    """Complete the fresh post receipt with just its original attempts' captured transitions."""
    result = receipt.result
    if (
        receipt.operation != "room_post"
        or not isinstance(result, dict)
        or (receipt.tenant_id, receipt.org_id, receipt.actor_user_id)
        != (actor.tenant_id, actor.org_id, actor.user_id)
        or receipt.member_period_id is None
        or result.get("messageVersion") != 1
        or not receipt.digest_version.startswith("tenant-hmac-v1:")
    ):
        raise _initial_status_unavailable()
    ids = result.get("assignmentIds")
    if not isinstance(ids, list) or not ids:
        raise _initial_status_unavailable()
    try:
        assignments = {UUID(value) for value in ids}
        request_id = UUID(str(result["requestId"]))
        message_id = UUID(str(result["messageId"]))
    except (KeyError, AttributeError, TypeError, ValueError):
        raise _initial_status_unavailable() from None
    await lock_journal_writer(db, actor, receipt.room_id)
    message, version = RoomMessage, RoomMessageVersion
    pair = (
        (
            await db.execute(
                select(message, version)
                .join(version, version.message_id == message.id)
                .where(
                    message.id == message_id,
                    message.current_version == 1,
                    version.version == 1,
                    version.receipt_id == receipt.id,
                    *(model.room_id == receipt.room_id for model in (message, version)),
                    *(model.org_id == actor.org_id for model in (message, version)),
                    *(model.tenant_id == actor.tenant_id for model in (message, version)),
                )
            )
        )
        .tuples()
        .one_or_none()
    )
    if pair is None or result.get("threadId") != str(pair[0].thread_id):
        raise _initial_status_unavailable()
    admitted = verify_room_message_version(*pair, receipt)
    if len(assignments) != len(ids) or len(assignments) != len(admitted.agent_ids):
        raise _initial_status_unavailable()

    source, attempt = RoomAssignmentStatusOutbox, RoomAssignment
    scope = (
        source.tenant_id == actor.tenant_id,
        source.org_id == actor.org_id,
        source.room_id == receipt.room_id,
        source.request_id == request_id,
        source.origin_kind == "assignment",
        source.attempt_no == 1,
        source.assignment_id.in_(assignments),
        source.origin_id == source.assignment_id,
    )
    rows = list(
        await db.scalars(
            select(source)
            .join(attempt, attempt.id == source.assignment_id)
            .where(
                *scope,
                attempt.room_id == receipt.room_id,
                attempt.tenant_id == actor.tenant_id,
                attempt.org_id == actor.org_id,
                attempt.request_id == request_id,
                attempt.input_message_id == message_id,
                attempt.input_version == 1,
                attempt.agent_id.in_(admitted.agent_ids),
                attempt.attempt_no == 1,
            )
            .order_by(source.seq)
        )
    )
    seen: set[UUID] = set()
    for row in rows:
        if row.assignment_id not in seen:
            if not (row.status == "queued" and row.is_current and row.coarse_changed):
                raise _initial_status_unavailable()
            seen.add(row.assignment_id)
        anchor = await _anchor(db, row, receipt_id=receipt.id)
        if anchor is None or anchor.audience != "room" or not anchor.private_period_active:
            raise _initial_status_unavailable()
        await _publish_assignment_status(db, actor, row, anchor)
    if seen != assignments:
        raise _initial_status_unavailable()
    await db.execute(delete(source).where(*scope, source.seq.in_([row.seq for row in rows])))


async def project_room_statuses(
    db: AsyncSession,
    actor: OrgContext,
    room_id: UUID,
    *,
    limit: int = _BATCH,
) -> int:
    """Consume a room's committed source order while its snapshot and journal are serialized."""
    if not 1 <= limit <= _BATCH:
        raise ValueError("Unsupported Room status batch size")
    await lock_journal_writer(db, actor, room_id)
    source = RoomAssignmentStatusOutbox
    scope = (
        source.tenant_id == actor.tenant_id,
        source.org_id == actor.org_id,
        source.room_id == room_id,
    )
    rows = list(await db.scalars(select(source).where(*scope).order_by(source.seq).limit(limit)))
    for row in rows:
        anchor = await _anchor(db, row)
        if anchor is None:
            continue
        if row.origin_kind == "assignment":
            await _publish_assignment_status(db, actor, row, anchor)
        else:
            await append_wait_event(db, actor, row, anchor)
    if rows:
        await db.execute(delete(source).where(*scope, source.seq.in_([row.seq for row in rows])))
    reviews = await project_followup_reviews(db, actor, room_id, limit=limit)
    return len(rows) + reviews


async def recover_room_statuses() -> None:
    """The leader only discovers routing IDs. Each room drains in its own bounded transaction."""
    global _scan_after
    source = RoomAssignmentStatusOutbox
    candidates = select(source.room_id, source.tenant_id, source.org_id)
    reviews = pending_reviews()
    if _scan_after:
        candidates = candidates.where(source.room_id > _scan_after)
        reviews = reviews.where(RoomSupplement.room_id > _scan_after)
    pending = candidates.union(reviews).subquery()
    period = RoomMemberPeriod
    now = datetime.now(UTC)
    actor_id = (
        select(period.user_id)
        .where(
            period.user_id.in_(
                active_org_user_ids(period.org_id, period.tenant_id).correlate(period)
            ),
            period.room_id == Room.id,
            period.tenant_id == Room.tenant_id,
            period.org_id == Room.org_id,
            period.joined_at <= now,
            period.ended_at.is_(None),
            or_(period.valid_until.is_(None), period.valid_until > now),
        )
        .order_by(period.user_id)
        .limit(1)
        .scalar_subquery()
    )
    query = (
        select(Room.id, Room.tenant_id, Room.org_id, actor_id)
        .join(
            pending,
            and_(
                pending.c.room_id == Room.id,
                pending.c.org_id == Room.org_id,
                pending.c.tenant_id == Room.tenant_id,
            ),
        )
        .where(Room.archived_at.is_(None), Room.deleted_at.is_(None))
        .order_by(Room.id)
        .limit(_ROOMS)
    )
    async with platform_session("rooms.status_projection") as db:
        rooms = (await db.execute(query)).all()
    _scan_after = rooms[-1][0] if len(rooms) == _ROOMS else None
    for room_id, tenant_id, org_id, user_id in rooms:
        if user_id is None:
            continue
        actor = OrgContext(tenant_id=tenant_id, org_id=org_id, user_id=user_id)
        try:
            async with tenant_session(actor) as db:
                if is_postgres(db):
                    await db.execute(text("SET LOCAL lock_timeout = '200ms'"))
                await project_room_statuses(db, actor, room_id)
                await db.commit()
        except Exception as error:
            logger.warning(
                "Room status projection deferred room_id=%s error=%s", room_id, type(error).__name__
            )
