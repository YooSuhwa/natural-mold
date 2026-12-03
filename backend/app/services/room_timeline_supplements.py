"""Project an undispatched requester's supplement without reading its body or physical IDs."""

from sqlalchemy import case, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.authz.org_context import OrgContext
from app.exceptions import AppError
from app.models.room_journal import RoomCommandReceipt, RoomEvent
from app.models.room_supplement import RoomSupplement
from app.schemas.room_timeline import RoomTimelineItem
from app.services.room_timeline_scope import RoomTimelineScope
from app.services.room_timeline_work_scope import assignment_detail_authority, timeline_work_source


async def project_supplement_review(
    db: AsyncSession, actor: OrgContext, scope: RoomTimelineScope, event: RoomEvent
) -> RoomTimelineItem | None:
    if (
        event.audience != "requester"
        or event.recipient_user_id != actor.user_id
        or event.origin_kind != "supplement"
        or event.assignment_id is None
        or event.request_id is None
        or event.status != "needs_review"
        or (event.ordinal, event.frame, event.object_version) != (1, 0, 1)
    ):
        return None
    source = RoomSupplement
    receipt = RoomCommandReceipt
    settled = await db.scalar(
        select(source.task_id)
        .join(receipt, receipt.id == source.receipt_id)
        .where(
            source.id == event.origin_id,
            source.room_id == scope.room_id,
            source.tenant_id == actor.tenant_id,
            source.org_id == actor.org_id,
            source.assignment_id == event.assignment_id,
            source.request_id == event.request_id,
            source.member_period_id == scope.period_id,
            source.requester_user_id == actor.user_id,
            source.placement.in_(("running", "held")),
            source.review_required_at.is_not(None),
            source.dispatched_at.is_(None),
            source.policy_version == event.policy_version,
            receipt.room_id == source.room_id,
            receipt.tenant_id == source.tenant_id,
            receipt.org_id == source.org_id,
            receipt.actor_user_id == source.requester_user_id,
            receipt.member_period_id == source.member_period_id,
            receipt.operation == "room_followup",
            receipt.result["requestId"].as_string() == str(event.request_id),
            receipt.result["assignmentId"].as_string() == str(event.assignment_id),
            receipt.result["workStatus"].as_string()
            == case(
                (source.placement == "running", "waiting"), (source.placement == "held", "held")
            ),
        )
    )
    if settled is None:
        return None
    try:
        work = await timeline_work_source(
            db, actor, scope.room_id, event.assignment_id, scope.authz, scope.policy
        )
        if (work.period_id, work.request.id, work.attempt.task_id) != (
            scope.period_id,
            event.request_id,
            settled,
        ):
            return None
        await assignment_detail_authority(
            db, actor, work.attempt, work.request, work.period_id, scope.authz
        )
    except AppError as error:
        if error.status in (403, 404):
            return None
        raise
    return RoomTimelineItem(
        id=event.origin_id,
        kind="supplement",
        assignment_id=event.assignment_id,
        status="needs_review",
        version=1,
    )
