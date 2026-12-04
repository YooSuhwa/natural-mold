"""Resolve a trusted execution entry through its persisted room attempt and hidden conversation."""

from dataclasses import dataclass
from typing import Literal
from uuid import UUID

from sqlalchemy import and_, exists, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import lazyload, load_only

from app.authz.room_access import room_not_found
from app.authz.room_execution_wait import (
    check_resumed_room_intent,
    check_room_question_wait,
    load_room_question_wait,
    require_room_answer_receipt,
)
from app.authz.room_peer_sender import ROOM_HANDOFF, ROOM_PEER_QUESTION, handoff_sender, peer_sender
from app.authz.room_physical_source import matches_room_source
from app.conversation_runs.room_controls import ROOM_CONTROL_METADATA_KEY, verified_control_version
from app.guardrails.pinning import ADMISSION_METADATA_KEY
from app.models.approval_request import ApprovalRequest
from app.models.conversation import ROOM_SOURCE, Conversation
from app.models.conversation_run import ConversationRun
from app.models.conversation_run_input import ConversationRunInput
from app.models.room_peer_delegation import RoomPeerDelegation
from app.models.room_work import RoomAssignment, RoomRequest, RoomTask
from app.models.room_work_execution import RoomAssignmentRun, RoomDelivery, RoomExecutionBinding
from app.models.room_work_wait import RoomQuestionWait

# Narrow projections must not expire payloads or change loader strategies on caller-held entities.
_PROVENANCE_IDENTITY = "room_execution_provenance"

type ApprovalStage = Literal["decision", "resume", "history"]


@dataclass(frozen=True, slots=True)
class ExecutionEntry:
    kind: Literal["assignment", "input", "run", "approval", "question"]
    id: UUID
    stage: ApprovalStage = "decision"


@dataclass(frozen=True, slots=True)
class ExecutionRows:
    assignment: RoomAssignment
    request: RoomRequest
    binding: RoomExecutionBinding
    conversation: Conversation
    run: ConversationRun | None
    input_id: UUID | None
    approval: ApprovalRequest | None
    question: RoomQuestionWait | None


async def _assignment(
    db: AsyncSession, assignment_id: UUID
) -> tuple[RoomAssignment, RoomRequest, RoomExecutionBinding, Conversation]:
    a, t, r, b, c = RoomAssignment, RoomTask, RoomRequest, RoomExecutionBinding, Conversation
    stmt = (
        select(a, r, b, c)
        .select_from(a)
        .join(t, and_(t.id == a.task_id, t.request_id == a.request_id, t.room_id == a.room_id))
        .join(r, and_(r.id == t.request_id, r.room_id == t.room_id))
        .join(
            b,
            and_(
                b.id == a.binding_id,
                b.task_id == t.id,
                b.request_id == r.id,
                b.room_id == a.room_id,
                b.room_agent_id == a.room_agent_id,
                b.agent_id == a.agent_id,
                b.requester_user_id == r.requester_user_id,
            ),
        )
        .join(
            c,
            and_(
                c.id == b.conversation_id,
                c.source == ROOM_SOURCE,
                c.user_id == r.requester_user_id,
                c.agent_id == a.agent_id,
            ),
        )
        .where(
            a.id == assignment_id,
            b.conversation_source == ROOM_SOURCE,
            *(model.org_id == a.org_id for model in (t, r, b, c)),
            *(model.tenant_id == a.tenant_id for model in (t, r, b, c)),
        )
        .options(
            lazyload("*"),
            load_only(
                c.id,
                c.source,
                c.user_id,
                c.agent_id,
                c.org_id,
                c.tenant_id,
                c.runtime_policy_hash,
                c.runtime_policy_version,
                raiseload=True,
            ),
        )
        .execution_options(
            identity_token=_PROVENANCE_IDENTITY, populate_existing=True, autoflush=False
        )
    )
    row = (await db.execute(stmt)).tuples().one_or_none()
    if row is None:
        raise room_not_found()
    return row


async def _input(db: AsyncSession, input_id: UUID) -> ConversationRunInput:
    q = ConversationRunInput
    row = await db.scalar(
        select(q)
        .where(q.id == input_id, q.status.in_(("pending", "claimed", "failed")))
        .options(
            load_only(
                q.id,
                q.source,
                q.status,
                q.conversation_id,
                q.run_id,
                q.agent_id,
                q.user_id,
                q.sender_task_id,
                q.sender_run_id,
                q.sender_conversation_id,
                q.delivery_key,
                q.client_request_id,
                raiseload=True,
            )
        )
        .execution_options(
            identity_token=_PROVENANCE_IDENTITY, populate_existing=True, autoflush=False
        )
    )
    if row is None:
        raise room_not_found()
    return row


async def _delivery(db: AsyncSession, queued: ConversationRunInput) -> RoomDelivery:
    d = RoomDelivery
    if (
        queued.source not in ("chat", ROOM_PEER_QUESTION, ROOM_HANDOFF)
        or queued.client_request_id != f"room:{queued.id}"
    ):
        raise room_not_found()
    query = (
        select(d)
        .where(
            d.id == queued.id,
            d.input_id == queued.id,
            d.status == "accepted",
            d.delivery_key == queued.delivery_key,
            d.conversation_id == queued.conversation_id,
        )
        .execution_options(
            identity_token=_PROVENANCE_IDENTITY, populate_existing=True, autoflush=False
        )
    )
    if queued.source == "chat":
        query = query.where(
            ~select(RoomPeerDelegation.id)
            .where(
                RoomPeerDelegation.child_task_id == d.task_id,
            )
            .exists()
        )
    row = await db.scalar(query)
    if row is None:
        raise room_not_found()
    if queued.source in (ROOM_PEER_QUESTION, ROOM_HANDOFF):
        resolve_sender = handoff_sender if queued.source == ROOM_HANDOFF else peer_sender
        sender = await resolve_sender(db, row.assignment_id, row.room_id)
        if sender is None or (
            queued.sender_task_id,
            queued.sender_run_id,
            queued.sender_conversation_id,
        ) != (sender.task_id, sender.run_id, sender.conversation_id):
            raise room_not_found()
    elif (queued.sender_task_id, queued.sender_run_id, queued.sender_conversation_id) != (
        row.task_id,
        None,
        None,
    ):
        raise room_not_found()
    return row


async def _physical(db: AsyncSession, run_id: UUID) -> tuple[RoomAssignmentRun, ConversationRun]:
    result = await db.execute(
        select(RoomAssignmentRun, ConversationRun)
        .select_from(RoomAssignmentRun)
        .join(RoomRequest, RoomRequest.id == RoomAssignmentRun.request_id)
        .join(ConversationRun, ConversationRun.id == RoomAssignmentRun.run_id)
        .where(
            RoomAssignmentRun.run_id == run_id,
            RoomRequest.room_id == RoomAssignmentRun.room_id,
            ConversationRun.conversation_id == RoomAssignmentRun.conversation_id,
            ConversationRun.tenant_id == RoomAssignmentRun.tenant_id,
            ConversationRun.org_id == RoomAssignmentRun.org_id,
            matches_room_source(),
        )
        .options(
            lazyload("*"),
            load_only(
                ConversationRun.id,
                ConversationRun.conversation_id,
                ConversationRun.source,
                ConversationRun.run_source,
                ConversationRun.user_id,
                ConversationRun.agent_id,
                ConversationRun.tenant_id,
                ConversationRun.org_id,
                ConversationRun.parent_run_id,
                ConversationRun.interrupt_id,
                ConversationRun.status,
                ConversationRun.is_active,
                ConversationRun.invoker_type,
                ConversationRun.resource_owner_user_id,
                ConversationRun.on_behalf_of_user_id,
                ConversationRun.credential_subject_user_id,
                ConversationRun.runtime_policy_version,
                ConversationRun.runtime_policy_hash,
                raiseload=True,
            ),
        )
        .execution_options(
            identity_token=_PROVENANCE_IDENTITY, populate_existing=True, autoflush=False
        )
    )
    row = result.tuples().one_or_none()
    if row is None:
        raise room_not_found()
    return row


async def load_run_control_version(db: AsyncSession, run: ConversationRun) -> int | None:
    """Read a verified run's contract after checking its requester, period and agent."""
    run_ids = {run.id}
    if run.parent_run_id is not None:
        run_ids.add(run.parent_run_id)
    metadata = ConversationRun.metadata_json
    rows = await db.execute(
        select(
            ConversationRun.id,
            metadata[ROOM_CONTROL_METADATA_KEY],
            metadata.op("->")(ROOM_CONTROL_METADATA_KEY).is_not(None),
            metadata[ADMISSION_METADATA_KEY]["surface"].as_string(),
        ).where(
            ConversationRun.id.in_(run_ids),
            ConversationRun.tenant_id == run.tenant_id,
            ConversationRun.org_id == run.org_id,
            ConversationRun.user_id == run.user_id,
            ConversationRun.conversation_id == run.conversation_id,
            ConversationRun.agent_id == run.agent_id,
        )
    )
    versions = {
        run_id: verified_control_version(marker, present=present, room_text=surface == "room_text")
        for run_id, marker, present, surface in rows
    }
    if versions.keys() != run_ids:
        raise room_not_found()
    return versions[run.id]


def _matches_attempt(link: RoomAssignmentRun | RoomDelivery, assignment: RoomAssignment) -> bool:
    return (
        link.assignment_id,
        link.binding_id,
        link.tenant_id,
        link.org_id,
        link.room_id,
        link.request_id,
        link.task_id,
    ) == (
        assignment.id,
        assignment.binding_id,
        assignment.tenant_id,
        assignment.org_id,
        assignment.room_id,
        assignment.request_id,
        assignment.task_id,
    )


async def _lookup_approval(
    db: AsyncSession, approval_id: UUID, stage: ApprovalStage
) -> ApprovalRequest:
    p = ApprovalRequest
    stmt = select(p).where(
        p.id == approval_id,
        p.source == ROOM_SOURCE,
        p.kind == "tool",
        p.room_assignment_id.is_not(None),
        p.run_id.is_not(None),
        p.resource_type.is_(None),
        p.api_run_id.is_(None),
        p.trigger_id.is_(None),
        p.trigger_run_id.is_(None),
        p.workflow_run_id.is_(None),
        p.workflow_step_run_id.is_(None),
    )
    if stage == "resume":
        stmt = stmt.where(p.room_resume_encrypted.is_not(None), p.room_resume_encrypted != "")
    elif stage == "history":
        stmt = stmt.where(p.status != "pending")
    row = await db.scalar(
        stmt.options(
            load_only(
                p.id,
                p.room_assignment_id,
                p.conversation_id,
                p.run_id,
                p.org_id,
                p.tenant_id,
                p.agent_id,
                p.subject_user_id,
                p.requester_user_id,
                p.decider_user_id,
                p.status,
                p.policy_hash,
                p.policy_version,
                p.interrupt_id,
                p.resumed_run_id,
                raiseload=True,
            )
        ).execution_options(
            identity_token=_PROVENANCE_IDENTITY, populate_existing=True, autoflush=False
        )
    )
    if row is None:
        raise room_not_found()
    return row


async def _require_recorded_interrupt(
    db: AsyncSession, run: ConversationRun, interrupt_id: str
) -> None:
    """A sibling decision is valid only within the group recorded by the same physical run."""
    if not run.interrupt_id or not interrupt_id:
        raise room_not_found()
    if run.interrupt_id == interrupt_id:
        return
    marks = ConversationRun.metadata_json["room_interrupts"]
    recorded = exists().where(
        ConversationRun.id == run.id,
        marks[run.interrupt_id].as_boolean().is_(True),
        marks[interrupt_id].as_boolean().is_(True),
    )
    if not await db.scalar(select(recorded)):
        raise room_not_found()


def _check_approval(
    row: ApprovalRequest,
    run: ConversationRun,
    assignment: RoomAssignment,
    requester: UUID,
    stage: ApprovalStage,
) -> None:
    if (
        row.room_assignment_id != assignment.id
        or (row.conversation_id, row.tenant_id, row.org_id, row.agent_id)
        != (run.conversation_id, run.tenant_id, run.org_id, run.agent_id)
        or (row.policy_version, row.policy_hash)
        != (run.runtime_policy_version, run.runtime_policy_hash)
        or (row.subject_user_id, row.requester_user_id, row.decider_user_id) != (requester,) * 3
        or not row.interrupt_id
        or run.status != "interrupted"
        or not run.interrupt_id
    ):
        raise room_not_found()
    if stage == "history":
        return
    if row.resumed_run_id is not None:
        raise room_not_found()
    if stage == "decision":
        reason = (
            assignment.hold_reason if assignment.wait_reason == "held" else assignment.wait_reason
        )
        if (
            row.status != "pending"
            or assignment.status != "waiting"
            or reason not in ("approval", "question", "connection", "peer_approval")
            or (reason == "peer_approval" and row.interrupt_id != run.interrupt_id)
        ):
            raise room_not_found()
    elif stage != "resume" or row.status not in ("approved", "edited", "rejected", "expired"):
        raise room_not_found()


async def _require_run_lineage(
    db: AsyncSession,
    run: ConversationRun,
    link: RoomAssignmentRun,
    assignment: RoomAssignment,
    *,
    delivered: bool,
    history: bool,
) -> None:
    if link.parent_run_id != run.parent_run_id:
        raise room_not_found()
    if run.source == "resume":
        if run.parent_run_id is None or run.parent_run_id == run.id or delivered:
            raise room_not_found()
        parent_link, parent = await _physical(db, run.parent_run_id)
        if (
            not _matches_attempt(parent_link, assignment)
            or parent_link.request_run_number >= link.request_run_number
        ):
            raise room_not_found()
        await check_resumed_room_intent(db, run, parent, assignment)
    elif run.source != "chat" or run.parent_run_id is not None or not delivered:
        raise room_not_found()

    if not history:
        newer = exists().where(
            RoomAssignmentRun.assignment_id == assignment.id,
            RoomAssignmentRun.request_run_number > link.request_run_number,
        )
        if await db.scalar(select(newer)):
            raise room_not_found()


async def load_execution_rows(db: AsyncSession, entry: ExecutionEntry) -> ExecutionRows:
    """Never infer an attempt from the conversation or from the most recent room message."""
    approval = None
    question = None
    physical = None
    delivery = None
    queued = None
    run = None
    input_id = None
    run_id = None
    if entry.kind == "input":
        queued = await _input(db, entry.id)
        if queued.status == "failed":
            raise room_not_found()
        run_id = queued.run_id
    elif entry.kind == "run":
        run_id = entry.id
    elif entry.kind == "approval":
        approval = await _lookup_approval(db, entry.id, entry.stage)
        run_id = approval.run_id
    elif entry.kind == "question":
        question = await load_room_question_wait(db, entry.id)
        run_id = question.run_id
    elif entry.kind != "assignment":
        raise room_not_found()
    if run_id is not None:
        physical, run = await _physical(db, run_id)
        if queued is None:
            queued = await _input(db, physical.input_id)
        if run.is_active and queued.status != "claimed":
            raise room_not_found()
        if (queued.id, queued.run_id, queued.conversation_id) != (
            physical.input_id,
            run.id,
            run.conversation_id,
        ):
            raise room_not_found()
    if queued is not None:
        input_id = queued.id
        if queued.source == "resume":
            if run is None or run.source != "resume" or queued.status != "claimed":
                raise room_not_found()
        else:
            delivery = await _delivery(db, queued)
    if physical:
        assignment_id = physical.assignment_id
    elif delivery:
        assignment_id = delivery.assignment_id
    elif entry.kind == "assignment":
        assignment_id = entry.id
    else:
        raise room_not_found()

    assignment, request, binding, conversation = await _assignment(db, assignment_id)
    history = entry.stage == "history" and (approval is not None or question is not None)
    pinned = (assignment.policy_version, assignment.policy_hash)
    if None in pinned or pinned != (
        conversation.runtime_policy_version,
        conversation.runtime_policy_hash,
    ):
        raise room_not_found()
    if run and pinned != (run.runtime_policy_version, run.runtime_policy_hash):
        raise room_not_found()
    if not history and (
        not assignment.is_current or assignment.status not in ("queued", "running", "waiting")
    ):
        raise room_not_found()
    for link in (physical, delivery):
        if link and (
            not _matches_attempt(link, assignment) or link.conversation_id != conversation.id
        ):
            raise room_not_found()
    if queued and (queued.agent_id, queued.user_id) != (
        assignment.agent_id,
        request.requester_user_id,
    ):
        raise room_not_found()
    if run and physical:
        if (run.agent_id, run.user_id) != (assignment.agent_id, request.requester_user_id):
            raise room_not_found()
        await _require_run_lineage(
            db, run, physical, assignment, delivered=delivery is not None, history=history
        )
        if approval:
            await _require_recorded_interrupt(db, run, approval.interrupt_id)
            _check_approval(approval, run, assignment, request.requester_user_id, entry.stage)
        if question:
            await _require_recorded_interrupt(db, run, question.interrupt_id)
            check_room_question_wait(
                question, run, assignment, request.requester_user_id, entry.stage
            )
            if history:
                await require_room_answer_receipt(db, question, request.member_period_id)
    return ExecutionRows(
        assignment,
        request,
        binding,
        conversation,
        run,
        input_id,
        approval,
        question,
    )
