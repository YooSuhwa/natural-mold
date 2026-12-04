"""Carry a requester's held instruction across one explicitly answered Room interruption."""

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from uuid import UUID

from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import defer

from app.approvals import room_recording, service
from app.approvals.room_native_connection import require_product_connection
from app.approvals.room_product_tool_resume import product_wait_policy, verify_product_tool_slot
from app.authz.execution_transaction_tracker import inserted_in_transaction
from app.authz.org_context import OrgContext
from app.authz.room_execution_context import RoomExecutionContext
from app.authz.room_execution_scope import (
    room_context_for_approval,
    room_context_for_question,
    room_execution_preflight_current,
)
from app.authz.room_execution_wait import check_resumed_room_intent
from app.authz.scoping import private_scope_predicate
from app.authz.service import AuthzService
from app.conversation_gate.decisions import GateReason, GateRejected
from app.conversation_gate.room_delivery import room_policy_semantic_digest
from app.conversation_gate.room_question_fields import (
    checked_room_question_interrupt,
    room_question_runtime_enabled,
)
from app.conversation_gate.room_text import read_room_text_policy, room_text_commands_available
from app.exceptions import AppError
from app.feature_settings import CHAT_STEER, effective_setting
from app.guardrails.pinning import admission_policy_for_run
from app.models.approval_request import ApprovalRequest
from app.models.conversation import ROOM_SOURCE, Conversation
from app.models.conversation_run import ConversationRun
from app.models.room_supplement import RoomSupplement
from app.models.room_work import RoomAssignment
from app.models.room_work_execution import RoomAssignmentRun
from app.models.room_work_wait import RoomQuestionWait
from app.services.ag_ui_request_digest import ReceiptDigests, receipt_digests
from app.services.room_followup_review import mark_followup_review


@dataclass(frozen=True, slots=True)
class HeldFollowupPin:
    source_run_id: UUID
    branch_checkpoint_id: str | None
    interrupt_set_digest: str


def _digests(
    tenant_id: UUID,
    run: ConversationRun,
    wait_id: UUID,
    slot: service.PendingInterrupt,
    branch: str | None,
) -> ReceiptDigests:
    material = service.digest(
        [
            "room.followup.held.v1",
            str(run.id),
            str(run.conversation_id),
            str(wait_id),
            branch,
            slot.interrupt_id,
            list(slot.namespace),
            dict(slot.payload),
        ]
    )
    return receipt_digests(tenant_id, material, prohibit_original=True)


async def _enabled(db: AsyncSession, actor: OrgContext, run: ConversationRun) -> bool:
    if not room_text_commands_available() or run.captured_feature(CHAT_STEER) is not True:
        return False
    pin = admission_policy_for_run(run.metadata_json, actor.tenant_id)
    if not room_question_runtime_enabled(pin) or pin is None:
        return False
    if (await effective_setting(db, CHAT_STEER, actor)).value is not True:
        return False
    current = await read_room_text_policy(db, actor.tenant_id)
    return room_policy_semantic_digest(pin) == room_policy_semantic_digest(current)


async def _branch(db: AsyncSession, actor: OrgContext, run: ConversationRun) -> str | None:
    return (
        await db.execute(
            select(Conversation.active_branch_checkpoint_id).where(
                Conversation.source == ROOM_SOURCE,
                Conversation.id == run.conversation_id,
                private_scope_predicate(Conversation, actor),
                Conversation.agent_id == run.agent_id,
            )
        )
    ).scalar_one()


async def held_followup_pin(
    db: AsyncSession,
    actor: OrgContext,
    assignment: RoomAssignment,
    run: ConversationRun,
    *,
    authz: AuthzService | None = None,
) -> HeldFollowupPin | None:
    if (
        not assignment.is_current
        or assignment.status != "waiting"
        or assignment.hold_reason is not None
        or assignment.wait_reason not in {"approval", "question", "connection"}
        or run.status != "interrupted"
        or run.cancel_requested_at is not None
        or not run.interrupt_id
        or run.user_id != actor.user_id
        or not await _enabled(db, actor, run)
    ):
        return None
    if assignment.wait_reason == "approval":
        row = ApprovalRequest
        ids = await db.scalars(
            select(row.id).where(
                row.room_assignment_id == assignment.id,
                row.run_id == run.id,
                row.source == "room",
                row.decider_user_id == actor.user_id,
                row.interrupt_id == run.interrupt_id,
                row.status == "pending",
                row.expires_at > service.now(),
            )
        )
        resolve = room_context_for_approval
    else:
        wait = RoomQuestionWait
        ids = await db.scalars(
            select(wait.id).where(
                wait.assignment_id == assignment.id,
                wait.run_id == run.id,
                wait.target_user_id == actor.user_id,
                wait.kind == assignment.wait_reason,
                wait.interrupt_id == run.interrupt_id,
                wait.status == "pending",
                wait.expires_at > service.now(),
            )
        )
        resolve = room_context_for_question
    wait_id = ids.one_or_none()
    if wait_id is None:
        return None
    context = await resolve(db, wait_id, actor=actor, authz=authz, stage="decision")
    if (context.run_id, context.assignment_id, context.binding_id) != (
        run.id,
        assignment.id,
        assignment.binding_id,
    ):
        return None
    pending = await room_recording.room_checkpoint_interrupts(db, run, context)
    if (
        len(pending) != 1
        or pending[0].interrupt_id != run.interrupt_id
        or room_recording.room_wait_kind(pending[0]) != assignment.wait_reason
    ):
        return None
    policy = admission_policy_for_run(run.metadata_json, actor.tenant_id)
    if policy is None:
        return None
    try:
        slot = pending[0]
        if assignment.wait_reason == "question":
            value = room_recording.product_question_value(slot)
            if await checked_room_question_interrupt(policy, value, direction="egress") != value:
                return None
        elif assignment.wait_reason == "connection":
            await require_product_connection(db, context, run, slot, policy)
        else:
            if await product_wait_policy(db, context, run.id) != policy:
                return None
            approval = await db.get_one(
                ApprovalRequest, wait_id, options=[defer(ApprovalRequest.room_resume_encrypted)]
            )
            await verify_product_tool_slot(db, context, approval, slot, policy)
    except GateRejected as exc:
        if exc.reason in {
            GateReason.INVALID_ADMISSION,
            GateReason.UNSUPPORTED_FIELD,
            GateReason.POLICY_BLOCKED,
        }:
            return None
        raise
    except AppError as exc:
        if exc.status in (403, 404):
            return None
        raise
    branch = await _branch(db, actor, run)
    return HeldFollowupPin(
        run.id, branch, _digests(actor.tenant_id, run, wait_id, pending[0], branch).select(None)[1]
    )


async def _human_decision(
    db: AsyncSession, child: ConversationRun, assignment_id: UUID
) -> tuple[UUID, str] | None:
    # Automatic expiry is allowed to resume the rejection but cannot release a human follow-up.
    approval = await db.scalar(
        select(ApprovalRequest.id).where(
            ApprovalRequest.room_assignment_id == assignment_id,
            ApprovalRequest.run_id == child.parent_run_id,
            ApprovalRequest.resumed_run_id == child.id,
            ApprovalRequest.decided_by == child.user_id,
            ApprovalRequest.status.in_(("approved", "rejected")),
            ApprovalRequest.decided_at.is_not(None),
        )
    )
    if approval is not None:
        return approval, "approval"
    return (
        (
            await db.execute(
                select(RoomQuestionWait.id, RoomQuestionWait.kind).where(
                    RoomQuestionWait.assignment_id == assignment_id,
                    RoomQuestionWait.run_id == child.parent_run_id,
                    RoomQuestionWait.resumed_run_id == child.id,
                    RoomQuestionWait.target_user_id == child.user_id,
                    RoomQuestionWait.kind.in_(("question", "connection")),
                    RoomQuestionWait.status == "resumed",
                    RoomQuestionWait.decided_at.is_not(None),
                )
            )
        )
        .tuples()
        .one_or_none()
    )


async def bind_held_supplements(
    db: AsyncSession,
    context: RoomExecutionContext,
    child: ConversationRun,
    parent: ConversationRun,
    pending: Sequence[service.PendingInterrupt],
) -> None:
    if (
        not isinstance(context, RoomExecutionContext)
        or context.access != "execute"
        or not (context.approval_id or context.question_id)
        or not room_execution_preflight_current(db, context)
        or not inserted_in_transaction(db, ConversationRun.__tablename__, child.id)
        or child.parent_run_id != parent.id
        or context.run_id != parent.id
        or child.status != "queued"
    ):
        return
    filters = (
        RoomSupplement.assignment_id == context.assignment_id,
        RoomSupplement.requester_user_id == context.user_id,
        RoomSupplement.member_period_id == context.member_period_id,
        RoomSupplement.placement == "held",
        RoomSupplement.source_run_id == parent.id,
        RoomSupplement.delivery_run_id.is_(None),
        RoomSupplement.review_required_at.is_(None),
    )
    if not await db.scalar(select(RoomSupplement.id).where(*filters).limit(1)):
        return
    if (
        len(pending) != 1
        or pending[0].interrupt_id != child.interrupt_id
        or not await _enabled(db, context, parent)
        or child.captured_feature(CHAT_STEER) is not True
    ):
        await mark_followup_review(
            db, assignment_id=context.assignment_id, source_run_id=parent.id, placement="held"
        )
        return
    assignment = await db.get_one(RoomAssignment, context.assignment_id)
    await check_resumed_room_intent(db, child, parent, assignment)
    decision = await _human_decision(db, child, assignment.id)
    if decision is None or decision[0] != (context.approval_id or context.question_id):
        await mark_followup_review(
            db, assignment_id=context.assignment_id, source_run_id=parent.id, placement="held"
        )
        return
    branch = await _branch(db, context, parent)
    digests = _digests(context.tenant_id, parent, decision[0], pending[0], branch)
    keyed = [
        digest
        for version, digest in digests.values.items()
        if version.startswith("tenant-hmac-v1:")
    ]
    await db.execute(
        update(RoomSupplement)
        .where(
            *filters,
            RoomSupplement.branch_checkpoint_id == branch,
            RoomSupplement.source_input_id
            == select(RoomAssignmentRun.input_id)
            .where(
                RoomAssignmentRun.run_id == parent.id,
                RoomAssignmentRun.assignment_id == context.assignment_id,
                RoomAssignmentRun.binding_id == context.binding_id,
            )
            .scalar_subquery(),
            RoomSupplement.interrupt_set_digest.in_(keyed),
        )
        .values(delivery_run_id=child.id)
    )
    await mark_followup_review(
        db, assignment_id=context.assignment_id, source_run_id=parent.id, placement="held"
    )


async def held_supplement_ids(db: AsyncSession, room: RoomExecutionContext) -> tuple[UUID, ...]:
    """Only the mapped resume child can present these IDs to authenticated provider egress."""
    if (
        not isinstance(room, RoomExecutionContext)
        or room.access != "execute"
        or room.run_id is None
    ):
        return ()
    rows = select(RoomSupplement.id).where(
        RoomSupplement.delivery_run_id == room.run_id,
        RoomSupplement.placement == "held",
        RoomSupplement.review_required_at.is_(None),
        RoomSupplement.assignment_id == room.assignment_id,
        RoomSupplement.member_period_id == room.member_period_id,
        RoomSupplement.requester_user_id == room.user_id,
    )
    child = await db.get(ConversationRun, room.run_id)
    if (
        child is None
        or child.source != "resume"
        or child.status != "running"
        or child.parent_run_id is None
    ):
        return ()
    parent = await db.get(ConversationRun, child.parent_run_id)
    if (
        parent is None
        or child.captured_feature(CHAT_STEER) is not True
        or not await _enabled(db, room, parent)
    ):
        return ()
    assignment = await db.get_one(RoomAssignment, room.assignment_id)
    await check_resumed_room_intent(db, child, parent, assignment)
    decision = await _human_decision(db, child, room.assignment_id)
    if decision is None:
        return ()
    if decision[1] == "connection":
        from app.agent_runtime.room_news_connection import (
            require_run_news_connection,
            run_news_selection,
        )

        selection = run_news_selection(parent)
        if selection is None:
            return ()
        await require_run_news_connection(db, room, parent, selection.credential_id)
    branch = await _branch(db, room, child)
    return tuple(
        await db.scalars(
            rows.where(
                RoomSupplement.source_run_id == parent.id,
                RoomSupplement.branch_checkpoint_id == branch,
            ).order_by(RoomSupplement.sequence_no)
        )
    )


async def mark_linked_held_review(db: AsyncSession, *, delivery_run_id: UUID) -> None:
    """A resume may terminate before another provider call consumes its linked instructions."""
    await db.execute(
        update(RoomSupplement)
        .where(
            RoomSupplement.placement == "held",
            RoomSupplement.delivery_run_id == delivery_run_id,
            RoomSupplement.dispatched_at.is_(None),
            RoomSupplement.review_required_at.is_(None),
        )
        .values(review_required_at=datetime.now(UTC))
    )


async def review_abandoned_held(db: AsyncSession, assignment_id: UUID) -> None:
    """Closing every wait on the assignment leaves an undecided instruction for its requester."""
    await db.execute(
        update(RoomSupplement)
        .where(
            RoomSupplement.placement == "held",
            RoomSupplement.assignment_id == assignment_id,
            RoomSupplement.dispatched_at.is_(None),
            RoomSupplement.review_required_at.is_(None),
            RoomSupplement.delivery_run_id.is_(None),
        )
        .values(review_required_at=datetime.now(UTC))
    )
