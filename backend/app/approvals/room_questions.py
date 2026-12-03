"""Requester-only room connection answers and retirement of unanswered room questions."""

from __future__ import annotations

import logging
from datetime import datetime
from uuid import UUID

from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import defer

from app.agent_runtime.runtime.connection_guard_items import AuthDecision
from app.approvals import service
from app.approvals.inbox import InboxError
from app.authz.org_context import OrgContext
from app.authz.organization_execution_gateway import lock_room_command
from app.authz.room_execution_context import RoomExecutionContext
from app.authz.room_execution_scope import room_context_for_question
from app.database import platform_session, tenant_session
from app.feature_settings import PROJECTS_ROOMS, effective_setting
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
from app.services.conversation_run_steers import review_held_steers

logger = logging.getLogger(__name__)


def _stale() -> InboxError:
    return InboxError("room_answer_stale", "the assignment no longer waits for this answer")


def _identity(row: RoomQuestionWait) -> DeliveryIdentity:
    return DeliveryIdentity(
        tenant_id=row.tenant_id,
        org_id=row.org_id,
        user_id=row.target_user_id,
        conversation_id=row.conversation_id,
        public_run_id=str(row.id),
        run_id=row.run_id,
        source="room",
        parent_run_id=row.assignment_id,
        checkpoint_id=row.interrupt_id,
        purpose="room_question_waits.answer_encrypted.v1",
    )


async def _checked_interrupt(
    db: AsyncSession, row: RoomQuestionWait, context: RoomExecutionContext
) -> service.PendingInterrupt:
    from app.approvals.room_recording import room_checkpoint_interrupts, room_wait_kind

    run = await db.get(ConversationRun, row.run_id)
    if run is not None:
        for item in await room_checkpoint_interrupts(db, run, context):
            if item.interrupt_id == row.interrupt_id and room_wait_kind(item) == row.kind:
                return item
    raise _stale()


def _response(
    interrupt: service.PendingInterrupt, action: object, attempt: object
) -> InputRespondEntry:
    if action not in ("retry", "skip", "cancel") or type(attempt) is not int or attempt < 1:
        raise InboxError("invalid_room_answer", "expected a connection action and attempt", 422)
    current = interrupt.payload.get("attempt")
    if type(current) is not int or current != attempt:
        raise _stale()
    value = {"decisions": [{"type": "respond", "message": action, "attempt": attempt}]}
    if decision_problem(value, interrupt.payload) is not None:
        raise _stale()
    return InputRespondEntry(
        interrupt_id=interrupt.interrupt_id, namespace=list(interrupt.namespace), response=value
    )


def _slot_digest(interrupt: service.PendingInterrupt) -> str:
    return service.digest([interrupt.interrupt_id, list(interrupt.namespace), interrupt.payload])


async def answer_room_connection(
    db: AsyncSession, wait_id: UUID, *, actor: OrgContext, action: AuthDecision, attempt: int
) -> None:
    """Admit one finite connection action. The caller commits the intent with its queue position."""
    from app.approvals.room_waits import has_waiting_resume

    row = await db.scalar(
        select(RoomQuestionWait)
        .options(defer(RoomQuestionWait.answer_encrypted))
        .where(
            RoomQuestionWait.id == wait_id,
            RoomQuestionWait.target_user_id == actor.user_id,
            RoomQuestionWait.tenant_id == actor.tenant_id,
            RoomQuestionWait.org_id == actor.org_id,
        )
    )
    if row is None:
        raise InboxError("room_question_not_found", "question not found", 404)
    await lock_room_command(db, actor, row.room_id)
    assignment = await db.get(
        RoomAssignment, row.assignment_id, populate_existing=True, with_for_update=True
    )
    await db.refresh(row, ["status", "expires_at"], with_for_update=True)
    deadline = service.aware(row.expires_at)
    if assignment is None or row.status != "pending" or deadline <= service.now():
        raise _stale()
    context = await room_context_for_question(db, row.id, actor=actor, stage="decision")
    if row.kind != "connection":
        raise InboxError(
            "invalid_room_answer", "this wait requires an admitted question answer", 422
        )
    if await has_waiting_resume(db, assignment.id, row.run_id):
        raise _stale()
    setting = await effective_setting(db, PROJECTS_ROOMS, actor)
    if setting.reason == "operator_stop":
        raise InboxError("room_question_not_found", "question not found", 404)
    interrupt = await _checked_interrupt(db, row, context)
    _response(interrupt, action, attempt)
    sealed = await admit_private_delivery(
        db, _identity(row), {"action": action, "attempt": attempt, "slot": _slot_digest(interrupt)}
    )
    decided_at = service.now()
    if decided_at >= deadline:
        raise _stale()
    row.answer_encrypted = sealed
    row.status, row.decided_at = "answered", decided_at
    assignment.queued_at, assignment.queue_priority = decided_at, 1
    if setting.value is True:
        assignment.status, assignment.wait_reason, assignment.hold_reason = "queued", "turn", None
    else:
        assignment.status, assignment.wait_reason, assignment.hold_reason = (
            "waiting",
            "held",
            row.kind,
        )
    await db.flush()


async def load_room_answer(
    db: AsyncSession, assignment_id: UUID, *, wait_id: UUID | None = None
) -> tuple[RoomQuestionWait, InputRespondParams] | None:
    """Open the accepted action against the same physical checkpoint once its turn is held."""
    query = select(RoomQuestionWait.id).where(
        RoomQuestionWait.assignment_id == assignment_id,
        RoomQuestionWait.status == "answered",
    )
    if wait_id is not None:
        query = query.where(RoomQuestionWait.id == wait_id)
    ids = (await db.scalars(query.limit(2).with_for_update())).all()
    if not ids:
        return None
    if len(ids) != 1:
        raise _stale()
    context = await room_context_for_question(db, ids[0], stage="resume")
    row, sealed = (
        await db.execute(
            select(RoomQuestionWait, RoomQuestionWait.answer_encrypted).where(
                RoomQuestionWait.id == ids[0]
            )
        )
    ).one()
    if row.kind != "connection" or sealed is None:
        raise _stale()
    interrupt = await _checked_interrupt(db, row, context)
    answer = await open_delivery(db, _identity(row), sealed)
    if not isinstance(answer, dict) or answer.get("slot") != _slot_digest(interrupt):
        raise _stale()
    entry = _response(interrupt, answer.get("action"), answer.get("attempt"))
    return row, InputRespondParams(responses=[entry])


async def link_room_answer(db: AsyncSession, wait_id: UUID, resumed_run_id: UUID) -> None:
    """Consume only the answer named by the newly admitted physical continuation."""
    row = await db.get(RoomQuestionWait, wait_id, populate_existing=True, with_for_update=True)
    if row is None:
        raise _stale()
    child = await db.scalar(
        select(ConversationRun)
        .join(RoomAssignmentRun, RoomAssignmentRun.run_id == ConversationRun.id)
        .where(
            RoomAssignmentRun.assignment_id == row.assignment_id,
            RoomAssignmentRun.conversation_id == row.conversation_id,
            RoomAssignmentRun.parent_run_id == row.run_id,
            ConversationRun.id == resumed_run_id,
            ConversationRun.source == "resume",
            ConversationRun.parent_run_id == row.run_id,
        )
    )
    if child is None or (child.metadata_json or {}).get("resumed_interrupt_ids") != [
        row.interrupt_id
    ]:
        raise _stale()
    if row.status == "resumed" and row.resumed_run_id == resumed_run_id:
        return
    if (
        child.interrupt_id != row.interrupt_id
        or row.status != "answered"
        or row.answer_encrypted is None
    ):
        raise _stale()
    row.status, row.resumed_run_id, row.answer_encrypted = "resumed", resumed_run_id, None
    await db.flush()


async def retire_question_slots(db: AsyncSession, assignment_id: UUID, parent_run_id: UUID) -> None:
    """The newly mapped resume owns the checkpoint. Superseded slots stay in the ledger."""
    await db.execute(
        update(RoomQuestionWait)
        .where(
            RoomQuestionWait.assignment_id == assignment_id,
            RoomQuestionWait.run_id == parent_run_id,
            RoomQuestionWait.status.in_(("pending", "answered")),
        )
        .values(status="canceled", decided_at=service.now(), answer_encrypted=None)
    )


async def expire_one_question(db: AsyncSession, wait_id: UUID, *, now: datetime) -> bool:
    """An unanswered wait has no synthetic decision. Expiry can end only its current parent."""
    from app.approvals.room_waits import cancel_assignment_approvals, has_waiting_resume

    row = await db.scalar(
        select(RoomQuestionWait)
        .options(defer(RoomQuestionWait.answer_encrypted))
        .where(RoomQuestionWait.id == wait_id, RoomQuestionWait.status == "pending")
    )
    if row is None:
        return False
    await db.scalar(select(Room.id).where(Room.id == row.room_id).with_for_update())
    assignment = await db.get(
        RoomAssignment, row.assignment_id, populate_existing=True, with_for_update=True
    )
    await db.refresh(row, ["status", "expires_at"], with_for_update=True)
    if row.status != "pending" or service.aware(row.expires_at) > now:
        return False
    row.status, row.decided_at = "expired", now
    await db.flush()
    if (
        assignment is None
        or not assignment.is_current
        or assignment.status != "waiting"
        or (assignment.hold_reason if assignment.wait_reason == "held" else assignment.wait_reason)
        not in ("approval", "question", "connection")
    ):
        return True
    latest = (
        await db.execute(
            select(RoomAssignmentRun.run_id, ConversationRun.status)
            .join(ConversationRun, ConversationRun.id == RoomAssignmentRun.run_id)
            .where(
                RoomAssignmentRun.assignment_id == assignment.id,
                RoomAssignmentRun.binding_id == assignment.binding_id,
            )
            .order_by(RoomAssignmentRun.request_run_number.desc())
            .limit(1)
        )
    ).one_or_none()
    if latest != (row.run_id, "interrupted") or await has_waiting_resume(
        db, assignment.id, row.run_id
    ):
        return True
    await review_held_steers(db, row.run_id, row.interrupt_id)
    await cancel_assignment_approvals(db, assignment.id, reason="room_wait_expired")
    assignment.status, assignment.outcome = "failed", f"{row.kind}_expired"
    assignment.wait_reason, assignment.hold_reason = None, None
    assignment.force_new_conversation = True
    await db.flush()
    return True


async def expire_due_questions() -> int:
    cutoff = service.now()
    async with platform_session("scheduler.approval_expiry") as scan:
        due = (
            await scan.execute(
                select(
                    RoomQuestionWait.id,
                    RoomQuestionWait.tenant_id,
                    RoomQuestionWait.org_id,
                    RoomQuestionWait.target_user_id,
                )
                .where(RoomQuestionWait.status == "pending", RoomQuestionWait.expires_at <= cutoff)
                .order_by(RoomQuestionWait.expires_at, RoomQuestionWait.id)
            )
        ).all()
    handled = 0
    for wait_id, tenant_id, org_id, user_id in due:
        context = OrgContext(org_id=org_id, tenant_id=tenant_id, user_id=user_id)
        try:
            async with tenant_session(context) as db:
                expired = await expire_one_question(db, wait_id, now=cutoff)
                await db.commit()
                handled += int(expired)
        except Exception:
            logger.exception("Unable to expire room wait %s", wait_id)
    return handled
