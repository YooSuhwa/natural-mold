"""Record a room requester's decision now and resume its exact interrupt on its next turn."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any
from uuid import UUID

from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.approvals import service
from app.approvals.inbox import InboxError
from app.authz.org_context import OrgContext
from app.authz.organization_execution_gateway import lock_room_command
from app.authz.room_execution_context import RoomExecutionContext
from app.authz.room_execution_scope import room_context_for_approval
from app.feature_settings import PROJECTS_ROOMS, effective_setting
from app.models.approval_request import ApprovalRequest
from app.models.conversation_run import ConversationRun
from app.models.room import Room
from app.models.room_work import RoomAssignment
from app.models.room_work_execution import RoomAssignmentRun
from app.models.room_work_wait import RoomQuestionWait
from app.schemas.conversation_resume import InputRespondEntry, InputRespondParams
from app.security.ag_ui_delivery_envelope import (
    DeliveryIdentity,
    admit_private_delivery,
    open_delivery,
)
from app.services.conversation_resume_decisions import decision_problem


def _missing() -> InboxError:
    return InboxError("approval_not_found", "approval request not found", 404)


def _identity(row: ApprovalRequest) -> DeliveryIdentity:
    if not (row.run_id and row.org_id and row.conversation_id and row.room_assignment_id):
        raise _missing()
    return DeliveryIdentity(
        tenant_id=row.tenant_id,
        org_id=row.org_id,
        user_id=row.decider_user_id,
        conversation_id=row.conversation_id,
        public_run_id=str(row.id),
        run_id=row.run_id,
        source="room",
        parent_run_id=row.room_assignment_id,
        checkpoint_id=row.interrupt_id,
        purpose="approval_requests.room_resume.v1",
    )


async def _checked_interrupt(
    db: AsyncSession, row: ApprovalRequest, context: RoomExecutionContext
) -> service.PendingInterrupt:
    from app.approvals.room_native_peer import (
        RoomNativePeerWait,
        peer_review_slot,
        peer_wait_reason,
    )
    from app.approvals.room_product_tool_resume import product_wait_policy, verify_product_tool_slot
    from app.approvals.room_recording import room_checkpoint_interrupts
    from app.models.room_peer_delegation import RoomPeerDelegation

    run = await db.get(ConversationRun, row.run_id)
    if run is not None:
        pending = await room_checkpoint_interrupts(db, run, context)
        for item in pending:
            if isinstance(item, RoomNativePeerWait):
                if (
                    len(pending) != 1
                    or row.interrupt_id != item.interrupt_id
                    or row.namespace
                    or await peer_wait_reason(db, context, item) != "peer_approval"
                ):
                    break
                peer = await db.get_one(RoomPeerDelegation, item.receipt_id)
                slot = peer_review_slot(peer, item.interrupt_id)
                if service.args_digest(slot.payload) == row.args_digest:
                    return slot
                break
            if (
                item.interrupt_id == row.interrupt_id
                and list(item.namespace) == row.namespace
                and service.approval_actions(item.payload) is not None
                and service.args_digest(item.payload) == row.args_digest
            ):
                policy = await product_wait_policy(db, context, run.id)
                if policy is not None:
                    if len(pending) != 1:
                        raise InboxError("approval_stale", "the run no longer waits for one tool")
                    await verify_product_tool_slot(db, context, row, item, policy)
                return item
    raise InboxError("approval_stale", "the run no longer waits for the reviewed arguments")


async def decide_room_approval(
    db: AsyncSession,
    row: ApprovalRequest,
    *,
    decisions: Sequence[Mapping[str, Any]],
    actor: OrgContext,
    expiry: bool = False,
) -> None:
    """CAS the decision and queue its continuation in the caller's transaction."""
    if (
        row.source != "room"
        or row.room_assignment_id is None
        or row.run_id is None
        or (row.tenant_id, row.org_id, row.decider_user_id)
        != (actor.tenant_id, actor.org_id, actor.user_id)
    ):
        raise _missing()
    room_id = await db.scalar(
        select(RoomAssignment.room_id).where(RoomAssignment.id == row.room_assignment_id)
    )
    if room_id is None:
        raise _missing()
    await lock_room_command(db, actor, room_id)
    assignment = await db.get(
        RoomAssignment, row.room_assignment_id, with_for_update=True, populate_existing=True
    )
    await db.refresh(row, with_for_update=True)
    if assignment is None:
        raise _missing()
    if row.status != "pending":
        raise InboxError("approval_stale", "the approval request was already decided")
    is_due = service.aware(row.expires_at) <= service.now()
    if expiry != is_due:
        raise InboxError("approval_expired", "the approval request is outside its decision period")
    context = await room_context_for_approval(db, row.id, actor=actor, stage="decision")
    # The only user-controlled input admitted in this stage is a finite decision enum.
    # An edit or a free-text rejection will need the typed room input gate.
    if len(decisions) != len(row.actions) or any(
        set(item) != {"type"} or item["type"] not in ("approve", "reject") for item in decisions
    ):
        raise InboxError("invalid_decision", "this room request takes approve or reject only", 422)
    if await has_waiting_resume(db, assignment.id, row.run_id):
        raise InboxError("approval_stale", "another response is already queued for this run")
    interrupt = await _checked_interrupt(db, row, context)
    value = {"decisions": [dict(item) for item in decisions]}
    allowed = all(
        item["type"] in action.get("allowed_decisions", [])
        for item, action in zip(decisions, row.actions, strict=True)
    )
    if not allowed or decision_problem(value, interrupt.payload) is not None:
        raise InboxError("invalid_decision", "the decision is not allowed for this interrupt", 422)
    setting = await effective_setting(db, PROJECTS_ROOMS, actor)
    if setting.reason == "operator_stop":
        raise _missing()
    types = [str(item["type"]) for item in decisions]
    try:
        await service.claim(
            db,
            service.Claim(
                row.run_id,
                {row.interrupt_id: types},
                "expiry" if expiry else "inbox",
                None if expiry else actor.user_id,
            ),
        )
    except service.ApprovalStale as exc:
        raise InboxError("approval_stale", "the approval request was already decided") from exc
    if assignment.wait_reason == "peer_approval" or assignment.hold_reason == "peer_approval":
        from app.approvals.room_native_peer import apply_peer_decision

        await apply_peer_decision(db, context, assignment, row, enabled=setting.value is True)
        return
    if expiry:
        from app.services.room_followup_review import mark_followup_review

        await mark_followup_review(
            db, assignment_id=assignment.id, source_run_id=row.run_id, placement="held"
        )
    row.room_resume_encrypted = await admit_private_delivery(db, _identity(row), types)
    assignment.queue_priority = 1
    assignment.queued_at = service.now()
    if setting.value is True:
        assignment.status, assignment.wait_reason, assignment.hold_reason = "queued", "turn", None
    else:
        assignment.status, assignment.wait_reason, assignment.hold_reason = (
            "waiting",
            "held",
            "approval",
        )
    await db.flush()


async def load_room_resume(
    db: AsyncSession, assignment_id: UUID, *, approval_id: UUID | None = None
) -> tuple[ApprovalRequest, InputRespondParams] | None:
    """Open just the decision whose queue turn the caller holds, rechecking the checkpoint."""
    query = select(ApprovalRequest).where(
        ApprovalRequest.room_assignment_id == assignment_id,
        ApprovalRequest.source == "room",
        ApprovalRequest.status.in_(("approved", "rejected", "expired")),
        ApprovalRequest.resumed_run_id.is_(None),
        ApprovalRequest.room_resume_encrypted.is_not(None),
    )
    if approval_id is not None:
        query = query.where(ApprovalRequest.id == approval_id)
    matches = (await db.scalars(query.limit(2).with_for_update())).all()
    if not matches:
        return None
    if len(matches) != 1:
        raise InboxError("approval_stale", "the room assignment has competing continuations")
    row = matches[0]
    if row.room_resume_encrypted is None:
        raise InboxError("approval_stale", "the recorded decision is unavailable")
    context = await room_context_for_approval(db, row.id, stage="resume")
    interrupt = await _checked_interrupt(db, row, context)
    types = await open_delivery(db, _identity(row), row.room_resume_encrypted)
    if (
        not isinstance(types, list)
        or types != row.decisions
        or not all(item in ("approve", "reject") for item in types)
    ):
        raise InboxError("approval_stale", "the recorded decision does not match")
    value = {"decisions": [{"type": kind} for kind in types]}
    if decision_problem(value, interrupt.payload) is not None:
        raise InboxError("approval_stale", "the reviewed decision is no longer allowed")
    return row, InputRespondParams(
        responses=[
            InputRespondEntry(
                interrupt_id=row.interrupt_id, namespace=row.namespace, response=value
            )
        ]
    )


async def link_room_resume(db: AsyncSession, approval_id: UUID, resumed_run_id: UUID) -> None:
    """Consume the intent atomically with the new mapped physical resume and its worker job."""
    row = await db.get(ApprovalRequest, approval_id, with_for_update=True, populate_existing=True)
    if row is None or row.source != "room" or row.run_id is None or row.room_assignment_id is None:
        raise _missing()
    child = await db.scalar(
        select(ConversationRun)
        .select_from(RoomAssignmentRun)
        .join(ConversationRun, ConversationRun.id == RoomAssignmentRun.run_id)
        .where(
            RoomAssignmentRun.assignment_id == row.room_assignment_id,
            RoomAssignmentRun.run_id == resumed_run_id,
            RoomAssignmentRun.parent_run_id == row.run_id,
            RoomAssignmentRun.conversation_id == row.conversation_id,
            ConversationRun.conversation_id == row.conversation_id,
            ConversationRun.parent_run_id == row.run_id,
            ConversationRun.source == "resume",
        )
    )
    if child is None or (child.metadata_json or {}).get("resumed_interrupt_ids") != [
        row.interrupt_id
    ]:
        raise InboxError("approval_stale", "the resumed run is not bound to the decision")
    if row.resumed_run_id == resumed_run_id:
        return
    if child.interrupt_id != row.interrupt_id:
        raise InboxError("approval_stale", "the resumed run does not target this interrupt")
    if row.resumed_run_id is not None or row.room_resume_encrypted is None:
        raise InboxError("approval_stale", "the decision has no waiting continuation")
    row.resumed_run_id = resumed_run_id
    row.room_resume_encrypted = None
    await db.flush()


async def has_waiting_resume(db: AsyncSession, assignment_id: UUID, parent_run_id: UUID) -> bool:
    """Call with the assignment locked. A turn may carry exactly one named response."""
    approved = select(ApprovalRequest.id).where(
        ApprovalRequest.room_assignment_id == assignment_id,
        ApprovalRequest.run_id == parent_run_id,
        ApprovalRequest.room_resume_encrypted.is_not(None),
        ApprovalRequest.resumed_run_id.is_(None),
    )
    answered = select(RoomQuestionWait.id).where(
        RoomQuestionWait.assignment_id == assignment_id,
        RoomQuestionWait.run_id == parent_run_id,
        RoomQuestionWait.status == "answered",
        RoomQuestionWait.resumed_run_id.is_(None),
    )
    return bool(await db.scalar(select(approved.exists() | answered.exists())))


async def retire_other_room_slots(
    db: AsyncSession, assignment_id: UUID, parent_run_id: UUID
) -> None:
    """Retire the predecessor's cards only after the new physical run has been issued."""
    from app.approvals.room_questions import retire_question_slots

    await db.execute(
        update(ApprovalRequest)
        .where(
            ApprovalRequest.room_assignment_id == assignment_id,
            ApprovalRequest.run_id == parent_run_id,
            ApprovalRequest.status == "pending",
        )
        .values(status="canceled", decided_at=service.now(), reason="physical_run_resumed")
    )
    await retire_question_slots(db, assignment_id, parent_run_id)


async def cancel_assignment_approvals(
    db: AsyncSession, assignment_id: UUID, *, reason: str
) -> None:
    """The caller holds the assignment. Retire unanswered waits and discard unstarted answers."""
    scope = ApprovalRequest.room_assignment_id == assignment_id
    stamp = service.now()
    await db.execute(
        update(ApprovalRequest)
        .where(scope, ApprovalRequest.status == "pending")
        .values(status="canceled", reason=reason, decided_at=stamp)
    )
    await db.execute(
        update(ApprovalRequest)
        .where(scope, ApprovalRequest.room_resume_encrypted.is_not(None))
        .values(room_resume_encrypted=None)
    )
    await db.execute(
        update(RoomQuestionWait)
        .where(
            RoomQuestionWait.assignment_id == assignment_id,
            RoomQuestionWait.status.in_(("pending", "answered")),
        )
        .values(status="canceled", answer_encrypted=None, decided_at=stamp)
    )
    from app.services.room_followup_held import review_abandoned_held

    await review_abandoned_held(db, assignment_id)


async def retire_unresumable(db: AsyncSession, row: ApprovalRequest, *, revoked: bool) -> bool:
    """An expired, unusable wait cannot create a run, including after revocation."""
    assignment_id = row.room_assignment_id
    if not assignment_id or not row.run_id:
        return False
    room_id = await db.scalar(
        select(RoomAssignment.room_id).where(RoomAssignment.id == assignment_id)
    )
    if not room_id:
        return False
    await db.scalar(select(Room.id).where(Room.id == room_id).with_for_update())
    assignment = await db.get(
        RoomAssignment, assignment_id, with_for_update=True, populate_existing=True
    )
    await db.refresh(row, with_for_update=True)
    if row.status != "pending" or service.aware(row.expires_at) > service.now():
        return False
    if revoked:
        row.status, row.reason, row.decided_at = "canceled", "room_authority_lost", service.now()
    else:
        await service.claim(db, service.Claim(row.run_id, {row.interrupt_id: []}, "expiry", None))
    if assignment is None or not assignment.is_current or assignment.status != "waiting":
        return True
    reason = assignment.hold_reason if assignment.wait_reason == "held" else assignment.wait_reason
    if reason not in ("approval", "question", "connection", "peer_approval"):
        return True
    latest_run = await db.scalar(
        select(RoomAssignmentRun.run_id)
        .where(RoomAssignmentRun.assignment_id == assignment_id)
        .order_by(RoomAssignmentRun.request_run_number.desc())
        .limit(1)
    )
    if latest_run is not None and latest_run == row.run_id:
        if await has_waiting_resume(db, assignment.id, latest_run):
            return True
        assignment.status, assignment.wait_reason, assignment.hold_reason = "failed", None, None
        assignment.outcome = "authority_lost" if revoked else "approval_expired"
        assignment.force_new_conversation = True
        await cancel_assignment_approvals(db, assignment_id, reason="room_wait_ended")
    await db.flush()
    return True
