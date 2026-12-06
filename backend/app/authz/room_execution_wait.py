"""Persisted room question and resume receipts, inspected before opening a checkpoint."""

from typing import Literal
from uuid import UUID

from sqlalchemy import ColumnElement, and_, case, func, literal, or_, select, union_all
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import lazyload, load_only

from app.authz.audit_actions import APPROVAL_DECIDED, APPROVAL_EXPIRED
from app.authz.room_access import room_not_found
from app.authz.room_execution_context import RoomExecutionContext
from app.conversation_runs.room_controls import (
    ROOM_CONTROL_METADATA_KEY,
    SUPPORTED_ROOM_CONTROL_VERSIONS,
)
from app.guardrails.pinning import ADMISSION_METADATA_KEY
from app.models.approval_request import ApprovalRequest
from app.models.audit_event import AuditEvent
from app.models.conversation import ROOM_SOURCE
from app.models.conversation_run import RUN_ACTIVE_STATUSES, ConversationRun
from app.models.conversation_run_input import ConversationRunInput
from app.models.room_journal import RoomCommandReceipt
from app.models.room_work import RoomAssignment
from app.models.room_work_execution import RoomAssignmentRun
from app.models.room_work_wait import RoomQuestionWait

_PROVENANCE_IDENTITY = "room_execution_provenance"


async def room_approval_decision_audited(
    db: AsyncSession, context: RoomExecutionContext, *, resumed: ApprovalRequest | None = None
) -> bool:
    """Verify the decision, actor and audit entry for this particular paused Room run."""
    approval_id, parent_id = context.approval_id, context.run_id
    if resumed is not None:
        if context.run_id is None or resumed.resumed_run_id != context.run_id:
            return False
        approval_id, parent_id = resumed.id, resumed.run_id
    if approval_id is None or parent_id is None:
        return False
    approval, event = ApprovalRequest, AuditEvent
    expired = approval.status == "expired"
    human = (
        approval.status.in_(("approved", "rejected"))
        & (approval.channel == "inbox")
        & (approval.decided_by == context.user_id)
        & (event.actor_type == "user")
        & (event.actor_user_id == context.user_id)
        & (event.action == APPROVAL_DECIDED)
    )
    expiry = (
        expired
        & (approval.channel == "expiry")
        & approval.decided_by.is_(None)
        & (event.actor_type == "system")
        & event.actor_user_id.is_(None)
        & (event.action == APPROVAL_EXPIRED)
    )
    query = (
        select(approval.id)
        .join(event, event.target_id == str(approval_id))
        .where(
            approval.id == approval_id,
            approval.source == ROOM_SOURCE,
            approval.room_assignment_id == context.assignment_id,
            approval.conversation_id == context.conversation_id,
            approval.run_id == parent_id,
            approval.decider_user_id == context.user_id,
            approval.decided_at.is_not(None),
            approval.decision_no > 0,
            event.tenant_id == context.tenant_id,
            event.org_id == context.org_id,
            event.owner_user_id == context.user_id,
            event.target_type == "approval_request",
            event.target_owner_user_id == context.user_id,
            event.event_metadata["decision_no"].as_integer() == approval.decision_no,
            event.event_metadata["source"].as_string() == approval.source,
            event.event_metadata["channel"].as_string() == approval.channel,
            event.event_metadata["status"].as_string() == approval.status,
            human | expiry,
        )
    )
    return bool(await db.scalar(select(query.exists())))


async def load_room_question_wait(db: AsyncSession, wait_id: UUID) -> RoomQuestionWait:
    wait = RoomQuestionWait
    query = (
        select(wait)
        .where(
            wait.id == wait_id,
            or_(
                wait.status != "answered",
                and_(wait.answer_encrypted.is_not(None), wait.answer_encrypted != ""),
            ),
        )
        .options(
            lazyload("*"),
            load_only(
                wait.id,
                wait.tenant_id,
                wait.org_id,
                wait.room_id,
                wait.request_id,
                wait.task_id,
                wait.assignment_id,
                wait.conversation_id,
                wait.run_id,
                wait.interrupt_id,
                wait.target_user_id,
                wait.kind,
                wait.status,
                wait.decided_at,
                wait.resumed_run_id,
                raiseload=True,
            ),
        )
        .execution_options(
            populate_existing=True, autoflush=False, identity_token=_PROVENANCE_IDENTITY
        )
    )
    row = await db.scalar(query)
    if row is None:
        raise room_not_found()
    return row


def check_room_question_wait(
    row: RoomQuestionWait,
    run: ConversationRun,
    assignment: RoomAssignment,
    requester: UUID,
    stage: Literal["decision", "resume", "history"],
) -> None:
    if (
        (row.tenant_id, row.org_id, row.room_id, row.request_id, row.task_id, row.assignment_id)
        != (
            assignment.tenant_id,
            assignment.org_id,
            assignment.room_id,
            assignment.request_id,
            assignment.task_id,
            assignment.id,
        )
        or (row.tenant_id, row.org_id, row.conversation_id, row.run_id, row.target_user_id)
        != (run.tenant_id, run.org_id, run.conversation_id, run.id, requester)
        or run.user_id != requester
        or (
            row.kind not in ("question", "connection")
            and not (row.kind == "peer_reply" and stage == "resume")
        )
        or not row.interrupt_id
        or run.status != "interrupted"
        or not run.interrupt_id
    ):
        raise room_not_found()
    if stage == "history":
        if (
            row.status not in ("answered", "resumed")
            or row.decided_at is None
            or (
                row.kind == "connection"
                and (
                    assignment.identity_mode != "per_user"
                    or assignment.credential_subject_user_id != requester
                )
            )
        ):
            raise room_not_found()
        return
    if not assignment.is_current or row.resumed_run_id is not None:
        raise room_not_found()
    if stage == "decision":
        reason = (
            assignment.hold_reason if assignment.wait_reason == "held" else assignment.wait_reason
        )
        if (
            row.status == "pending"
            and row.decided_at is None
            and assignment.status == "waiting"
            and reason in ("approval", "question", "connection")
        ):
            return
    elif (
        stage == "resume"
        and row.status == "answered"
        and row.decided_at is not None
        and assignment.status == "running"
    ):
        return
    raise room_not_found()


async def require_room_answer_receipt(
    db: AsyncSession, wait: RoomQuestionWait, member_period_id: UUID
) -> None:
    """Grant historical reference access only for the typed decision that actually committed."""
    receipt = RoomCommandReceipt
    stamp = ConversationRun.metadata_json
    accepted = (
        select(receipt.id)
        .join(ConversationRun, ConversationRun.id == wait.run_id)
        .where(
            stamp[ROOM_CONTROL_METADATA_KEY].as_integer().in_(SUPPORTED_ROOM_CONTROL_VERSIONS),
            stamp[ADMISSION_METADATA_KEY]["surface"].as_string() == "room_text",
            receipt.room_id == wait.room_id,
            receipt.org_id == wait.org_id,
            receipt.tenant_id == wait.tenant_id,
            receipt.actor_user_id == wait.target_user_id,
            receipt.member_period_id == member_period_id,
            receipt.operation == "room_answer",
            receipt.result["waitId"].as_string() == str(wait.id),
            receipt.result["assignmentId"].as_string() == str(wait.assignment_id),
            receipt.result["requestId"].as_string() == str(wait.request_id),
            receipt.result["taskId"].as_string() == str(wait.task_id),
        )
    )
    if not await db.scalar(select(accepted.exists())):
        raise room_not_found()
    if wait.resumed_run_id is not None:
        child = (
            select(ConversationRun.id)
            .join(RoomAssignmentRun, RoomAssignmentRun.run_id == ConversationRun.id)
            .where(
                ConversationRun.id == wait.resumed_run_id,
                ConversationRun.parent_run_id == wait.run_id,
                ConversationRun.source == "resume",
                ConversationRun.conversation_id == wait.conversation_id,
                RoomAssignmentRun.parent_run_id == wait.run_id,
                RoomAssignmentRun.assignment_id == wait.assignment_id,
                _submitted_interrupt(db, literal(wait.interrupt_id)),
            )
        )
        if not await db.scalar(select(child.exists())):
            raise room_not_found()


def _submitted_interrupt(db: AsyncSession, interrupt: ColumnElement[str]) -> ColumnElement[bool]:
    """Inspect just the submitted IDs in SQL; the child may have paused again since then."""
    submitted = ConversationRun.metadata_json["resumed_interrupt_ids"]
    postgres = db.get_bind().dialect.name == "postgresql"
    typeof = func.json_typeof if postgres else func.json_type
    length = case((typeof(submitted) == "array", func.json_array_length(submitted)), else_=0)
    return and_(
        length == 1,
        typeof(submitted[0]) == ("string" if postgres else "text"),
        submitted[0].as_string() == interrupt,
    )


async def check_resumed_room_intent(
    db: AsyncSession,
    run: ConversationRun,
    parent: ConversationRun,
    assignment: RoomAssignment,
) -> None:
    """Match the *one* submitted receipt before the worker may open its sealed response."""
    if (
        run.source != "resume"
        or run.id == parent.id
        or run.parent_run_id != parent.id
        or parent.status != "interrupted"
        or (run.user_id, run.conversation_id, run.agent_id, run.org_id, run.tenant_id)
        != (
            parent.user_id,
            parent.conversation_id,
            parent.agent_id,
            parent.org_id,
            parent.tenant_id,
        )
        or (assignment.tenant_id, assignment.org_id, assignment.agent_id)
        != (run.tenant_id, run.org_id, run.agent_id)
    ):
        raise room_not_found()

    a, w = ApprovalRequest, RoomQuestionWait
    approval = (
        select(
            and_(
                a.room_assignment_id == assignment.id,
                a.tenant_id == assignment.tenant_id,
                a.org_id == assignment.org_id,
                a.run_id == parent.id,
                a.conversation_id == run.conversation_id,
                a.agent_id == run.agent_id,
                a.source == ROOM_SOURCE,
                a.kind == "tool",
                a.decider_user_id == run.user_id,
                a.requester_user_id == run.user_id,
                a.subject_user_id == run.user_id,
                or_(
                    and_(
                        a.status.in_(("approved", "edited", "rejected")),
                        a.decided_by == run.user_id,
                    ),
                    and_(a.status == "expired", a.channel == "expiry", a.decided_by.is_(None)),
                ),
                a.decided_at.is_not(None),
                a.room_resume_encrypted.is_(None),
                _submitted_interrupt(db, a.interrupt_id.expression),
            )
        )
        .select_from(a)
        .join(ConversationRun, ConversationRun.id == a.resumed_run_id)
        .where(a.resumed_run_id == run.id)
    )
    question = (
        select(
            and_(
                w.assignment_id == assignment.id,
                w.tenant_id == assignment.tenant_id,
                w.org_id == assignment.org_id,
                w.room_id == assignment.room_id,
                w.request_id == assignment.request_id,
                w.task_id == assignment.task_id,
                w.run_id == parent.id,
                w.conversation_id == run.conversation_id,
                w.target_user_id == run.user_id,
                w.kind.in_(("question", "connection", "peer_reply")),
                w.status == "resumed",
                w.decided_at.is_not(None),
                w.answer_encrypted.is_(None),
                _submitted_interrupt(db, w.interrupt_id.expression),
            )
        )
        .select_from(w)
        .join(ConversationRun, ConversationRun.id == w.resumed_run_id)
        .where(w.resumed_run_id == run.id)
    )
    linked = await db.scalars(
        union_all(approval, question).limit(2).execution_options(autoflush=False)
    )
    if list(linked) != [True]:
        raise room_not_found()

    link, queued = RoomAssignmentRun, ConversationRunInput
    command = (
        select(queued.id)
        .join_from(queued, link, link.input_id == queued.id)
        .where(
            link.assignment_id == assignment.id,
            link.run_id == run.id,
            link.parent_run_id == parent.id,
            link.conversation_id == run.conversation_id,
            queued.run_id == run.id,
            queued.conversation_id == run.conversation_id,
            queued.agent_id == run.agent_id,
            queued.user_id == run.user_id,
            queued.source == "resume",
            queued.client_request_id == f"command:{run.id}",
            queued.status == "claimed",
            queued.sender_task_id.is_(None),
            queued.sender_conversation_id.is_(None),
            queued.sender_run_id.is_(None),
        )
    )
    if run.status in RUN_ACTIVE_STATUSES:
        # discard_command removes the envelope at completion. Keep valid terminal provenance.
        command = command.where(queued.input_payload["sealed"].as_string() != "")
    if await db.scalar(command.execution_options(autoflush=False)) is None:
        raise room_not_found()
