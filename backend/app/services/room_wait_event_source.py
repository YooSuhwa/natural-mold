"""Project private, versioned Room interrupt state from its transactional source."""

from __future__ import annotations

from typing import TYPE_CHECKING

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.authz.org_context import OrgContext
from app.models.approval_request import ApprovalRequest
from app.models.room_work_execution import RoomAssignmentRun
from app.models.room_work_wait import RoomQuestionWait
from app.services.room_journal import append_event

if TYPE_CHECKING:
    from app.models.room_assignment_status import RoomAssignmentStatusOutbox
    from app.services.room_assignment_status_journal import StatusAnchor


async def append_wait_event(
    db: AsyncSession, actor: OrgContext, row: RoomAssignmentStatusOutbox, anchor: StatusAnchor
) -> None:
    if (
        not anchor.private_period_active
        or row.recipient_user_id is None
        or row.recipient_user_id != anchor.requester_user_id
        or (anchor.audience == "requester" and anchor.recipient_user_id != row.recipient_user_id)
        or row.coarse_changed
        or (row.tenant_id, row.org_id) != (actor.tenant_id, actor.org_id)
    ):
        return
    who, status, version = row.recipient_user_id, row.status, row.object_version
    if row.origin_kind == "approval" and row.wait_reason == "approval":
        valid = (version == 1 and status == "pending") or (
            version == 2 and status in {"approved", "edited", "rejected", "expired", "canceled"}
        )
        approval = ApprovalRequest
        origin = select(approval.run_id).where(
            approval.id == row.origin_id,
            approval.tenant_id == row.tenant_id,
            approval.org_id == row.org_id,
            approval.decider_user_id == who,
            approval.requester_user_id == who,
            approval.subject_user_id == who,
            approval.room_assignment_id == row.assignment_id,
            approval.source == "room",
            approval.kind == "tool",
        )
    elif row.origin_kind == "wait" and row.wait_reason in {"question", "connection"}:
        valid = (
            (version == 1 and status == "pending")
            or (version == 2 and status in {"answered", "expired", "canceled"})
            or (version == 3 and status in {"resumed", "expired", "canceled"})
        )
        wait = RoomQuestionWait
        origin = select(wait.run_id).where(
            wait.id == row.origin_id,
            wait.room_id == row.room_id,
            wait.tenant_id == row.tenant_id,
            wait.org_id == row.org_id,
            wait.request_id == row.request_id,
            wait.assignment_id == row.assignment_id,
            wait.target_user_id == who,
            wait.kind == row.wait_reason,
        )
    else:
        return
    if not valid or version is None:
        return
    # The anchor authenticates the original post, period and assignment. Bind the
    # recorded card to its physical run without comparing today's status to a past event.
    physical = RoomAssignmentRun
    provenance = select(physical.id).where(
        physical.run_id == origin.scalar_subquery(),
        physical.assignment_id == row.assignment_id,
        physical.request_id == row.request_id,
        physical.tenant_id == row.tenant_id,
        physical.room_id == row.room_id,
        physical.org_id == row.org_id,
    )
    if not await db.scalar(select(provenance.exists())):
        return
    event = await append_event(
        db,
        actor,
        room_id=row.room_id,
        kind=f"{row.origin_kind}.status",
        origin_kind=row.origin_kind,
        origin_id=row.origin_id,
        ordinal=version,
        frame=0,
        audience="requester",
        recipient_user_id=who,
        assignment_id=row.assignment_id,
        request_id=row.request_id,
        status=status,
        wait_reason=row.wait_reason,
        object_version=version,
        attempt_no=row.attempt_no,
        is_current=row.is_current,
        policy_version=anchor.policy_version,
    )
    if row.origin_kind == "wait" and status == "pending":
        from app.services.room_notifications import issue_room_notice

        await issue_room_notice(db, event, f"room.{row.wait_reason}", who, anchor.member_period_id)
