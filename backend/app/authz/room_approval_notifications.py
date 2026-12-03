"""Keep Room approval delivery, links and badges bound to the original requester."""

from collections import defaultdict
from collections.abc import Collection
from uuid import UUID

from sqlalchemy import ColumnElement, and_, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.authz.org_context import OrgContext
from app.exceptions import AppError
from app.models.approval_request import ApprovalRequest
from app.models.conversation import ROOM_SOURCE, Conversation
from app.models.notification import Notification

# A durable discriminator keeps a deleted assignment or request from becoming a personal bell.
ROOM_APPROVAL_TARGET = "room_approval"


async def room_approval_notice_link(
    db: AsyncSession, row: ApprovalRequest, ctx: OrgContext
) -> str | None:
    from app.approvals.room_visibility import room_approval_is_current

    if row.room_assignment_id is None or not await room_approval_is_current(db, row, ctx):
        return None
    return (await room_approval_notice_links(db, [row.id])).get(row.id)


async def room_approval_notice_links(
    db: AsyncSession, request_ids: Collection[UUID]
) -> dict[UUID, str]:
    """Build destinations from the assignments of already authorized requests."""
    if not request_ids:
        return {}
    from app.approvals.room_visibility import room_approval_locations

    destinations = await room_approval_locations(db, request_ids)
    return {
        request_id: f"/projects/{room_id}?assignment={assignment_id}"
        for request_id, (room_id, assignment_id) in destinations.items()
    }


async def readable_room_approval_notices(
    db: AsyncSession, ctx: OrgContext, scope: ColumnElement[bool]
) -> ColumnElement[bool]:
    """Filter before pagination, counts and updates. A personal target cannot confer Room access."""
    room_request = (
        select(ApprovalRequest.id)
        .outerjoin(Conversation, Conversation.id == ApprovalRequest.conversation_id)
        .where(
            ApprovalRequest.id == Notification.target_id,
            or_(
                ApprovalRequest.source == ROOM_SOURCE,
                ApprovalRequest.room_assignment_id.is_not(None),
                Conversation.source == ROOM_SOURCE,
            ),
        )
        .correlate(Notification)
        .exists()
    )
    ordinary = and_(
        Notification.target_type.is_distinct_from(ROOM_APPROVAL_TARGET),
        or_(Notification.target_type.is_distinct_from("approval_request"), ~room_request),
    )
    candidates = await db.execute(
        select(Notification.org_id, Notification.target_id)
        .distinct()
        .where(scope, Notification.target_type == ROOM_APPROVAL_TARGET)
    )
    by_org: dict[UUID, set[UUID]] = defaultdict(set)
    for org_id, target_id in candidates:
        if org_id is not None and target_id is not None:
            by_org[org_id].add(target_id)
    if not by_org:
        return ordinary
    from app.approvals.room_visibility import authorized_room_approval_ids

    allowed = []
    for org_id, ids in by_org.items():
        recipient = OrgContext(tenant_id=ctx.tenant_id, org_id=org_id, user_id=ctx.user_id)
        try:
            visible = await authorized_room_approval_ids(db, recipient, ids)
        except AppError as error:
            if error.status < 500:
                raise
            continue
        if visible:
            allowed.append(and_(Notification.org_id == org_id, Notification.target_id.in_(visible)))
    if not allowed:
        return ordinary
    return or_(ordinary, and_(Notification.target_type == ROOM_APPROVAL_TARGET, or_(*allowed)))
