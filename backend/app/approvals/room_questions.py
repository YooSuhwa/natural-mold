"""Requester-only room decisions and retirement of unanswered room questions."""

from __future__ import annotations

import logging
from collections.abc import Mapping
from datetime import datetime
from typing import Literal
from uuid import UUID

from pydantic import ValidationError
from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import defer

from app.agent_runtime.runtime.connection_guard_items import AuthDecision
from app.agent_runtime.tools.ask_user import AskUserInput, AskUserOption
from app.approvals import service
from app.approvals.inbox import InboxError
from app.authz.org_context import OrgContext
from app.authz.organization_execution_gateway import lock_room_command
from app.authz.room_execution_context import RoomExecutionContext
from app.authz.room_execution_scope import (
    room_context_for_question,
    room_execution_preflight_current,
)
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
            from app.approvals.room_native_peer import RoomNativePeerWait

            if row.kind == "peer_reply":
                if (
                    isinstance(item, RoomNativePeerWait)
                    and item.receipt_id == row.id
                    and item.interrupt_id == row.interrupt_id
                ):
                    return item
            elif item.interrupt_id == row.interrupt_id and room_wait_kind(item) == row.kind:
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


def _answer_entry(
    kind: str, interrupt: service.PendingInterrupt, decision: Mapping[str, object]
) -> InputRespondEntry:
    if kind == "connection" and decision.keys() == {"action", "attempt"}:
        return _response(interrupt, decision["action"], decision["attempt"])
    # Only the ordinal of a single active, identified choice can cross this boundary.
    # A replacement checkpoint is checked again when opening the sealed decision.
    invalid = InboxError("invalid_room_answer", "expected an active choice on this question", 422)
    if kind != "question" or decision.keys() != {"option_index"}:
        raise invalid
    payload = interrupt.payload
    args = payload
    if payload.get("type") != "ask_user":
        # The physical checkpoint reader normalizes native asks and HITL tool
        # prompts to the same action list. An ordinal addresses just one question.
        actions = payload.get("action_requests")
        if (
            not isinstance(actions, list)
            or len(actions) != 1
            or not isinstance(actions[0], Mapping)
            or actions[0].get("name") != "ask_user"
        ):
            raise invalid
        args = actions[0].get("args")
    try:
        question = AskUserInput.model_validate(args, strict=True)
    except ValidationError:
        raise invalid from None
    index = decision["option_index"]
    options = question.options or []
    if question.mode != "option_list" or question.maxSelections != 1:
        raise invalid
    if type(index) is not int or not 0 <= index < len(options):
        raise invalid
    option = options[index]
    if not isinstance(option, AskUserOption) or option.disabled or not option.id:
        raise invalid
    ids = [item.id for item in options if isinstance(item, AskUserOption)]
    if ids.count(option.id) != 1:
        raise invalid
    response = {"decisions": [{"type": "respond", "message": option.id}]}
    if decision_problem(response, payload) is not None:
        raise invalid
    return InputRespondEntry(
        interrupt_id=interrupt.interrupt_id,
        namespace=list(interrupt.namespace),
        response=response,
    )


async def answer_room_connection(
    db: AsyncSession, wait_id: UUID, *, actor: OrgContext, action: AuthDecision, attempt: int
) -> None:
    await _answer(db, wait_id, actor, "connection", {"action": action, "attempt": attempt})


async def select_room_question_option(
    db: AsyncSession, wait_id: UUID, *, actor: OrgContext, option_index: int
) -> None:
    """Select a native single-choice option. The caller supplies no text or option content."""
    await _answer(db, wait_id, actor, "question", {"option_index": option_index})


async def _answer(
    db: AsyncSession,
    wait_id: UUID,
    actor: OrgContext,
    kind: Literal["question", "connection"],
    decision: dict[str, object],
) -> None:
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
    if row.kind != kind:
        raise InboxError(
            "invalid_room_answer", "this wait requires an admitted question answer", 422
        )
    if await has_waiting_resume(db, assignment.id, row.run_id):
        raise _stale()
    setting = await effective_setting(db, PROJECTS_ROOMS, actor)
    if setting.reason == "operator_stop":
        raise InboxError("room_question_not_found", "question not found", 404)
    interrupt = await _checked_interrupt(db, row, context)
    if decision.get("type") == "room_answer":
        from app.services.room_answer_proof import verify_room_answer_decision

        await verify_room_answer_decision(db, row, interrupt, decision, context=context)
    else:
        await _require_legacy_wait(db, row)
        _answer_entry(kind, interrupt, decision)
    sealed = await admit_private_delivery(
        db, _identity(row), {**decision, "slot": _slot_digest(interrupt)}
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


async def _require_legacy_wait(db: AsyncSession, row: RoomQuestionWait) -> None:
    from app.guardrails.pinning import admission_policy_for_run
    from app.models.room_journal import RoomMessageVersion

    metadata = await db.scalar(
        select(ConversationRun.metadata_json).where(
            ConversationRun.id == row.run_id,
            ConversationRun.conversation_id == row.conversation_id,
        )
    )
    policy = admission_policy_for_run(metadata, row.tenant_id)
    if policy is not None and policy.surface == "room_text":
        raise _stale()
    # A missing/corrupt runtime stamp must not turn a checked product input
    # into a synthetic legacy fixture on the older structured-answer surface.
    revision = RoomMessageVersion
    protected_origin = (
        select(RoomAssignment.id)
        .join(
            revision,
            (revision.room_id == RoomAssignment.room_id)
            & (revision.message_id == RoomAssignment.input_message_id)
            & (revision.version == RoomAssignment.input_version),
        )
        .where(
            RoomAssignment.id == row.assignment_id,
            RoomAssignment.room_id == row.room_id,
            revision.receipt_id.is_not(None),
        )
    )
    if await db.scalar(select(protected_origin.exists())):
        raise _stale()


async def read_sealed_room_answer(
    db: AsyncSession, row: RoomQuestionWait, *, context: RoomExecutionContext
) -> dict[str, object]:
    """Open the original sealed intent for the worker bound to this pending continuation."""
    if (
        not room_execution_preflight_current(db, context)
        or context.access != "execute"
        or (
            context.question_id,
            context.run_id,
            context.assignment_id,
            context.conversation_id,
            context.user_id,
            context.tenant_id,
            context.org_id,
        )
        != (
            row.id,
            row.run_id,
            row.assignment_id,
            row.conversation_id,
            row.target_user_id,
            row.tenant_id,
            row.org_id,
        )
        or row.status != "answered"
    ):
        raise _stale()
    blob = await db.scalar(
        select(RoomQuestionWait.answer_encrypted).where(
            RoomQuestionWait.id == row.id, RoomQuestionWait.status == "answered"
        )
    )
    if blob is None:
        raise _stale()
    answer = await open_delivery(db, _identity(row), blob)
    if not isinstance(answer, dict):
        raise _stale()
    return dict(answer)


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
    row = await db.get_one(RoomQuestionWait, ids[0])
    interrupt = await _checked_interrupt(db, row, context)
    answer = await read_sealed_room_answer(db, row, context=context)
    if answer.get("slot") != _slot_digest(interrupt):
        raise _stale()
    if row.kind == "peer_reply":
        from app.services.room_peer_reply import verified_reply_entry

        entry = await verified_reply_entry(db, context, row, interrupt, answer)
    elif answer.get("type") == "room_answer":
        from app.services.room_answer_proof import verify_room_answer_decision

        entry = await verify_room_answer_decision(db, row, interrupt, answer, context=context)
    else:
        await _require_legacy_wait(db, row)
        answer.pop("slot")
        entry = _answer_entry(row.kind, interrupt, answer)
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
    if row.kind == "peer_reply":
        from app.models.room_peer_delegation import RoomPeerDelegation

        peer = await db.get(RoomPeerDelegation, row.id, with_for_update=True)
        if (
            peer is None
            or peer.status != "replied"
            or peer.parent_run_id != row.run_id
            or peer.parent_assignment_id != row.assignment_id
        ):
            raise _stale()
        peer.status = "delivered"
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
        not in ("approval", "question", "connection", "peer_reply", "peer_approval")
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
