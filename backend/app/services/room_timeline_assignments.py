"""Recipient-scoped work cards backed by immutable Room journal transitions."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Literal, cast
from uuid import UUID

from sqlalchemy import Select, and_, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.authz.org_context import OrgContext
from app.authz.room_execution_scope import room_context_for_approval, room_context_for_question
from app.authz.room_work_audience import (
    RoomWaitAudience,
    require_room_work_audience,
)
from app.conversation_gate.room_text import room_text_commands_available
from app.exceptions import AppError
from app.models.approval_request import ApprovalRequest
from app.models.room_journal import RoomEvent
from app.models.room_work_command import RoomWorkCommand
from app.models.room_work_wait import RoomQuestionWait
from app.schemas.room_timeline import RoomTimelineAssignment, RoomTimelineItem, RoomTimelineMessage
from app.services.room_timeline_answers import WaitControls, pending_wait_controls
from app.services.room_timeline_scope import RoomTimelineScope
from app.services.room_timeline_supplements import project_supplement_review
from app.services.room_timeline_work_scope import assignment_detail_authority, timeline_work_source
from app.services.room_timeline_work_scope import (
    authorize_assignment_detail as authorize_assignment_detail,
)
from app.services.room_work_command_scope import TERMINAL, room_version_retry_eligible

type _Status = Literal[
    "queued", "running", "waiting", "completed", "failed", "canceled", "rejected"
]
_STATUSES = frozenset({"queued", "running", "waiting", *TERMINAL})
_REASONS = frozenset(
    {
        "turn",
        "approval",
        "question",
        "connection",
        "budget",
        "stop",
        "held",
        "result_unknown",
        "observe_interrupt",
    }
)


def _recipient(actor: OrgContext, scope: RoomTimelineScope, event: RoomEvent) -> bool:
    scope.require_actor(actor)
    return (
        (event.tenant_id, event.org_id, event.room_id)
        == (actor.tenant_id, actor.org_id, scope.room_id)
        and (scope.assignment_id is None or scope.assignment_id == event.assignment_id)
        and (
            (event.audience == "room" and event.recipient_user_id is None)
            or (event.audience == "requester" and event.recipient_user_id == actor.user_id)
        )
    )


async def project_assignment(
    db: AsyncSession,
    actor: OrgContext,
    scope: RoomTimelineScope,
    event: RoomEvent,
    *,
    surface: Literal["timeline", "stream", "active", "active_collaboration"] = "timeline",
) -> RoomTimelineAssignment | None:
    if not (
        _recipient(actor, scope, event)
        and event.kind == "assignment.status"
        and event.origin_kind == "assignment"
        and event.origin_id == event.assignment_id
        and event.assignment_id is not None
        and event.object_version
        and event.status in _STATUSES
    ):
        return None
    try:
        work = await timeline_work_source(
            db,
            actor,
            scope.room_id,
            event.assignment_id,
            scope.authz,
            scope.policy,
            allow_tombstone=True,
        )
        attempt, request = work.attempt, work.request
        if (event.request_id, event.attempt_no, scope.period_id) != (
            request.id,
            attempt.attempt_no,
            work.period_id,
        ):
            return None
    except AppError as error:
        if error.status in (403, 404):
            return None
        raise
    requester = (request.requester_user_id, request.member_period_id) == (
        actor.user_id,
        work.period_id,
    )
    detail = False
    if requester and work.has_text:
        try:
            await assignment_detail_authority(
                db, actor, attempt, request, work.period_id, scope.authz
            )
            detail = True
        except AppError as error:
            if error.status not in (403, 404):
                raise
    if event.audience == "requester" and not detail:
        return None
    from app.services.room_file_publications import can_publish_assignment_file
    from app.services.room_followups import followup_placement
    from app.services.room_result_projection import can_publish_assignment_result

    live = (
        scope.writable
        and attempt.is_current
        and event.is_current is True
        and event.status == attempt.status
    )
    message = work.message
    controls = surface in ("timeline", "stream")
    through_seq = event.seq if surface == "stream" else None
    can_retry = bool(
        controls
        and not request.automation_event_id
        and live
        and room_text_commands_available()
        and detail
        and message.current_version
        and attempt.input_version
        and message.current_version > attempt.input_version
        and room_version_retry_eligible(attempt, message.current_version)
        and not await db.scalar(
            select(
                select(RoomWorkCommand.id)
                .where(
                    RoomWorkCommand.task_id == attempt.task_id,
                    RoomWorkCommand.status.in_(("stopping", "ready", "held")),
                )
                .exists()
            )
        )
    )
    can_publish = bool(
        controls
        and scope.writable
        and room_text_commands_available()
        and detail
        and (
            (
                live
                and await can_publish_assignment_result(
                    db,
                    actor,
                    room_id=scope.room_id,
                    assignment_id=attempt.id,
                    authz=scope.authz,
                    through_seq=through_seq,
                )
            )
            or await can_publish_assignment_file(
                db, actor, room_id=scope.room_id, assignment_id=attempt.id, authz=scope.authz
            )
        )
    )
    can_followup = bool(
        controls
        and live
        and detail
        and message.author_user_id == actor.user_id
        and "can_request" in scope.permissions
        and room_text_commands_available()
        and await followup_placement(db, actor, attempt, authz=scope.authz) is not None
    )
    can_cancel = (
        controls
        and live
        and attempt.status not in TERMINAL
        and (
            (requester and "can_request" in scope.permissions)
            or (
                request.requester_user_id != actor.user_id
                and "can_manage_work" in scope.permissions
            )
        )
    )
    from app.services.room_collaboration import plan_progress
    from app.services.room_handoffs import visible_handoff
    from app.services.room_peer_summary import peer_exchanges

    collaboration = surface != "active"
    peer_wait = live and event.status == "waiting" and attempt.wait_reason == "peer_reply"
    exchanges = (
        await peer_exchanges(db, actor, scope, attempt, request)
        if work.has_text and (collaboration or peer_wait)
        else []
    )
    reason = (
        event.wait_reason
        if detail and event.audience == "requester" and event.wait_reason in _REASONS
        else None
    )
    if live and event.status == "waiting":
        if peer_wait and exchanges:
            reason = "peer_reply"
        elif attempt.wait_reason == "peer_approval" and detail:
            reason = "peer_approval"
    return RoomTimelineAssignment(
        id=attempt.id,
        request_id=request.id,
        message_id=message.id,
        task_id=attempt.task_id,
        attempt_no=attempt.attempt_no,
        version=event.object_version,
        status=cast("_Status", event.status),
        wait_reason=reason,
        assignee=scope.directory.author("agent", attempt.agent_id),
        peer_exchanges=exchanges,
        plan_step=await plan_progress(
            db, request, attempt.id, through_seq=through_seq, can_publish=can_publish
        )
        if collaboration and detail
        else None,
        handoff=await visible_handoff(db, actor, attempt, scope.authz)
        if collaboration and detail
        else None,
        detail_allowed=detail,
        can_cancel=can_cancel,
        can_retry=can_retry,
        can_publish=can_publish,
        can_followup=can_followup,
        can_handoff=bool(
            controls
            and live
            and detail
            and requester
            and attempt.status == "completed"
            and not attempt.hold_reason
            and "can_request" in scope.permissions
            and room_text_commands_available()
        ),
    )


async def _wait_item(
    db: AsyncSession, actor: OrgContext, scope: RoomTimelineScope, event: RoomEvent
) -> RoomTimelineItem | None:
    if (
        event.audience != "requester"
        or event.assignment_id is None
        or event.request_id is None
        or not event.object_version
    ):
        return None
    if (
        event.kind == "approval.status"
        and event.origin_kind == "approval"
        and event.wait_reason == "approval"
        and event.status in ("pending", "approved", "edited", "rejected", "expired", "canceled")
    ):
        kind = "approval"
        resolver = room_context_for_approval
    elif (
        event.kind == "wait.status"
        and event.origin_kind == "wait"
        and event.wait_reason in ("question", "connection")
        and event.status in ("pending", "answered", "resumed", "expired", "canceled")
    ):
        kind = event.wait_reason
        resolver = room_context_for_question
    else:
        return None
    target = RoomWaitAudience(
        event.request_id,
        event.assignment_id,
        event.origin_id,
        cast("Literal['approval','question','connection']", kind),
    )
    try:
        if event.status == "pending":
            grant = await require_room_work_audience(
                db, actor, scope.room_id, target, authz=scope.authz
            )
            if grant.member_period_id != scope.period_id:
                return None
        else:
            if kind == "approval":
                source = select(ApprovalRequest.status).where(ApprovalRequest.id == event.origin_id)
            else:
                source = select(RoomQuestionWait.status).where(
                    RoomQuestionWait.id == event.origin_id, RoomQuestionWait.kind == kind
                )
            stored = await db.scalar(source)
            if stored != event.status and not (
                kind != "approval"
                and event.status == "answered"
                and stored in ("resumed", "expired", "canceled")
            ):
                return None
            proof = await resolver(
                db, event.origin_id, actor=actor, stage="history", authz=scope.authz
            )
            if (proof.room_id, proof.request_id, proof.assignment_id, proof.member_period_id) != (
                scope.room_id,
                event.request_id,
                event.assignment_id,
                scope.period_id,
            ):
                return None
        await timeline_work_source(
            db, actor, scope.room_id, event.assignment_id, scope.authz, scope.policy
        )
    except AppError as error:
        if error.status in (403, 404):
            return None
        raise
    controls = WaitControls()
    if event.status == "pending" and (event.object_version, event.ordinal, event.frame) == (
        1,
        1,
        0,
    ):
        controls = await pending_wait_controls(db, actor, scope, target)
    return RoomTimelineItem(
        id=event.origin_id,
        kind="wait",
        can_decide=controls.can_decide,
        answer=controls.answer,
        approval=controls.approval,
        wait_reason=cast("Literal['approval','question','connection']", kind),
        assignment_id=event.assignment_id,
        version=event.object_version,
        status=event.status,
    )


def current_wait_candidates(
    actor: OrgContext, scope: RoomTimelineScope
) -> Select[tuple[RoomEvent]]:
    event, approval, wait = RoomEvent, ApprovalRequest, RoomQuestionWait
    now = datetime.now(UTC)
    live_approval = select(approval.id).where(
        approval.id == event.origin_id,
        approval.room_assignment_id == event.assignment_id,
        approval.tenant_id == actor.tenant_id,
        approval.org_id == actor.org_id,
        approval.requester_user_id == actor.user_id,
        approval.subject_user_id == actor.user_id,
        approval.decider_user_id == actor.user_id,
        approval.kind == "tool",
        approval.source == "room",
        approval.status == "pending",
        approval.decided_at.is_(None),
        approval.expires_at > now,
    )
    live_wait = select(wait.id).where(
        wait.id == event.origin_id,
        wait.assignment_id == event.assignment_id,
        wait.request_id == event.request_id,
        wait.room_id == scope.room_id,
        wait.org_id == actor.org_id,
        wait.tenant_id == actor.tenant_id,
        wait.target_user_id == actor.user_id,
        wait.kind == event.wait_reason,
        wait.status == "pending",
        wait.expires_at > now,
    )
    return select(event).where(
        event.room_id == scope.room_id,
        event.tenant_id == actor.tenant_id,
        event.org_id == actor.org_id,
        event.audience == "requester",
        event.recipient_user_id == actor.user_id,
        event.status == "pending",
        event.object_version == 1,
        event.ordinal == 1,
        event.frame == 0,
        or_(
            and_(event.kind == "wait.status", event.origin_kind == "wait", live_wait.exists()),
            and_(
                event.kind == "approval.status",
                event.origin_kind == "approval",
                event.wait_reason == "approval",
                live_approval.exists(),
            ),
        ),
    )


async def project_current_wait(
    db: AsyncSession, actor: OrgContext, scope: RoomTimelineScope, *, through: int
) -> RoomTimelineItem | None:
    """Keep the sole current decision reachable even when its journal entry paged out."""
    scope.require_actor(actor)
    if scope.assignment_id is None or scope.archived:
        return None
    candidates = (
        await db.scalars(
            current_wait_candidates(actor, scope)
            .where(RoomEvent.assignment_id == scope.assignment_id, RoomEvent.seq <= through)
            .limit(2)
        )
    ).all()
    if len(candidates) != 1:
        return None
    item = await _wait_item(db, actor, scope, candidates[0])
    return item if item is not None and item.can_decide else None


async def current_approval_for_work(
    db: AsyncSession,
    actor: OrgContext,
    scope: RoomTimelineScope,
    *,
    assignment_id: UUID,
    request_id: UUID,
    through: int,
) -> UUID | None:
    """Check the sole pending slot with its native issuer for an already authorized work row."""
    scope.require_actor(actor)
    if scope.archived or scope.assignment_id not in (None, assignment_id):
        return None
    candidates = (
        await db.scalars(
            current_wait_candidates(actor, scope)
            .where(RoomEvent.assignment_id == assignment_id, RoomEvent.seq <= through)
            .limit(2)
        )
    ).all()
    if len(candidates) != 1:
        return None
    event = candidates[0]
    if event.kind != "approval.status" or event.request_id != request_id:
        return None
    target = RoomWaitAudience(request_id, assignment_id, event.origin_id, "approval")
    controls = await pending_wait_controls(db, actor, scope, target)
    return event.origin_id if controls.can_decide else None


async def project_result(
    db: AsyncSession, actor: OrgContext, scope: RoomTimelineScope, event: RoomEvent
) -> tuple[RoomTimelineItem, RoomTimelineMessage | None] | None:
    if (
        not _recipient(actor, scope, event)
        or event.kind != "result.published"
        or event.assignment_id is None
    ):
        return None
    from app.services.room_result_projection import read_room_result_event

    view = await read_room_result_event(db, actor, event, authz=scope.authz)
    if view is None:
        return None
    public = view.audience == "room" and event.audience == "room"
    assignment_id = view.assignment_id
    thread_id = view.id
    if public:
        from app.services.room_timeline_messages import public_room_message_slot

        try:
            source = await timeline_work_source(
                db,
                actor,
                scope.room_id,
                view.assignment_id,
                scope.authz,
                scope.policy,
                allow_tombstone=True,
            )
        except AppError as error:
            if error.status not in (403, 404):
                raise
            if scope.assignment_id is not None:
                return None
            assignment_id = None
        else:
            if (
                source.message.id == view.thread_id
                or await public_room_message_slot(
                    db,
                    actor,
                    room_id=scope.room_id,
                    message_id=view.thread_id,
                    policy=scope.policy,
                )
                is not None
            ):
                thread_id = view.thread_id
            else:
                thread_id = source.message.id
    item = RoomTimelineItem(
        id=view.id,
        kind="result",
        assignment_id=assignment_id,
        message_id=view.id if public else None,
        result_version=view.version if public else None,
        version=2 if public and event.origin_kind == "publication" else view.version,
        status=view.status,
        can_publish=scope.writable and room_text_commands_available() and view.can_publish,
        body=view.body,
    )
    message = (
        RoomTimelineMessage(
            id=view.id,
            thread_id=thread_id,
            assignment_id=assignment_id,
            version=view.version,
            state="posted",
            created_at=event.created_at,
            body=view.body,
            author=scope.directory.author("agent", view.agent_id),
        )
        if public
        else None
    )
    return item, message


async def project_item(
    db: AsyncSession, actor: OrgContext, scope: RoomTimelineScope, event: RoomEvent
) -> RoomTimelineItem | None:
    if not _recipient(actor, scope, event):
        return None
    if event.kind == "supplement.review_required":
        return await project_supplement_review(db, actor, scope, event)
    if event.kind in ("approval.status", "wait.status"):
        return await _wait_item(db, actor, scope, event)
    if event.kind == "result.published":
        result = await project_result(db, actor, scope, event)
        return result[0] if result else None
    if (
        event.kind != "file.published"
        or scope.assignment_id is not None
        or event.assignment_id is not None
        or (event.ordinal, event.frame) != (0, 0)
        or event.origin_kind != "room_file_version"
        or event.audience != "room"
    ):
        return None
    from app.services.room_file_publications import visible_file_metadata

    file = await visible_file_metadata(
        db, actor, room_id=scope.room_id, version_id=event.origin_id, authz=scope.authz
    )
    if file is None or file.version != event.object_version:
        return None
    return RoomTimelineItem(
        id=file.id,
        kind="file",
        version=file.version,
        status="published",
        file_version_id=file.id,
        name=file.name,
        media_type=file.media_type,
        byte_size=file.byte_size,
        sha256=file.sha256,
        created_at=file.created_at,
    )
