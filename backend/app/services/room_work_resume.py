"""Resume one room assignment after it has regained its execution slot."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import aliased, lazyload, load_only

from app.approvals import room_questions, room_recording, room_waits, service
from app.authz.execution_transaction_tracker import inserted_in_transaction
from app.authz.room_execution_context import RoomExecutionContext
from app.authz.room_execution_scope import (
    room_context_for_approval,
    room_context_for_question,
    room_context_for_run,
    room_execution_preflight_current,
)
from app.authz.room_execution_wait import check_resumed_room_intent
from app.authz.scoping import private_scope_predicate
from app.conversation_gate.admission_versions import recheck_policy_dependencies
from app.conversation_gate.decisions import GateReason, GateRejected
from app.conversation_gate.policy import GatePolicy, read_room_publication_policy
from app.conversation_gate.room_delivery import room_policy_semantic_digest
from app.conversation_gate.room_question_fields import room_question_runtime_enabled
from app.conversation_gate.room_resume import CheckedRoomResume, checked_question_answer
from app.conversation_runs import commands
from app.conversation_runs.jobs import enqueue_run
from app.conversation_runs.room_controls import (
    ROOM_CONTROL_METADATA_KEY,
    supports_room_controls,
    verified_control_version,
)
from app.exceptions import ConflictError
from app.guardrails.pinning import (
    ADMISSION_METADATA_KEY,
    admission_policy_for_input,
    admission_policy_for_run,
)
from app.models.approval_request import ApprovalRequest
from app.models.conversation import ROOM_SOURCE, Conversation
from app.models.conversation_run import ConversationRun
from app.models.conversation_run_input import ConversationRunInput
from app.models.room_work import RoomAssignment
from app.models.room_work_execution import RoomAssignmentRun
from app.models.room_work_wait import RoomQuestionWait
from app.schemas.conversation_resume import InputRespondParams
from app.security.ag_ui_delivery_envelope import admit_private_delivery
from app.services.chat_service import prepare_resumed_conversation
from app.services.conversation_resume_types import ResumePayload
from app.services.conversation_resume_validation import (
    build_resume_payload,
    validate_resume_payload,
)
from app.services.conversation_run_queue_persistence import persist_direct_input
from app.services.room_followup_held import bind_held_supplements
from app.services.room_followup_review import mark_followup_review
from app.services.room_queue_binding import bind_room_queue_run


@dataclass(frozen=True, slots=True, eq=False)
class RoomResumeInput:
    """Only references cross the inbox boundary. The answer comes from its sealed intent."""

    context: RoomExecutionContext
    run_id: UUID
    intent_id: UUID


def _stale() -> ConflictError:
    return ConflictError("ROOM_RESUME_STALE", "이 배정에서 재개할 수 있는 응답을 찾을 수 없습니다.")


async def waiting_room_answer(
    db: AsyncSession, assignment_id: UUID
) -> tuple[ApprovalRequest | RoomQuestionWait, InputRespondParams]:
    approval = await room_waits.load_room_resume(db, assignment_id)
    question = await room_questions.load_room_answer(db, assignment_id)
    if approval is not None and question is None:
        return approval
    if question is not None and approval is None:
        return question
    raise _stale()


async def room_parent_admission_policy(
    db: AsyncSession, context: RoomExecutionContext, parent_id: UUID
) -> GatePolicy:
    found = (
        await db.execute(
            select(ConversationRun, ConversationRunInput)
            .join(RoomAssignmentRun, RoomAssignmentRun.run_id == ConversationRun.id)
            .join(ConversationRunInput, ConversationRunInput.id == RoomAssignmentRun.input_id)
            .options(
                load_only(ConversationRun.metadata_json),
                load_only(
                    ConversationRunInput.user_id,
                    ConversationRunInput.admission_policy_version,
                    ConversationRunInput.admission_policy_snapshot,
                    ConversationRunInput.admission_detector_version,
                    ConversationRunInput.admission_inspection_status,
                ),
            )
            .where(
                ConversationRun.id == parent_id,
                ConversationRun.status == "interrupted",
                ConversationRun.conversation_id == context.conversation_id,
                private_scope_predicate(ConversationRun, context),
                RoomAssignmentRun.binding_id == context.binding_id,
                RoomAssignmentRun.assignment_id == context.assignment_id,
                ConversationRunInput.agent_id == context.agent_id,
                ConversationRunInput.run_id == parent_id,
                ConversationRunInput.conversation_id == context.conversation_id,
            )
        )
    ).one_or_none()
    if found is None:
        raise GateRejected(GateReason.INVALID_ADMISSION)
    parent, original_input = found
    policy = admission_policy_for_input(original_input, context)
    if policy is None or policy != admission_policy_for_run(
        parent.metadata_json, context.tenant_id
    ):
        raise GateRejected(GateReason.INVALID_ADMISSION)
    if policy.surface == "room_text":
        metadata = parent.metadata_json or {}
        version = verified_control_version(
            metadata.get(ROOM_CONTROL_METADATA_KEY), present=ROOM_CONTROL_METADATA_KEY in metadata
        )
        if (
            not supports_room_controls(version)
            or commands.is_legacy(metadata)
            or not room_question_runtime_enabled(policy)
        ):
            raise GateRejected(GateReason.UNSUPPORTED_FIELD)
        current = await read_room_publication_policy(db, context.tenant_id)
        if room_policy_semantic_digest(current) != room_policy_semantic_digest(policy):
            raise GateRejected(GateReason.STALE_POLICY)
        await recheck_policy_dependencies(db, current)
    return policy


async def record_room_resume_input(db: AsyncSession, post: RoomResumeInput) -> ConversationRunInput:
    """Transfer one durable, ID-addressed answer to the newly accepted run's worker command."""
    context = post.context
    if (
        not isinstance(context, RoomExecutionContext)
        or not room_execution_preflight_current(db, context)
        or context.access != "execute"
        or (context.approval_id or context.question_id) != post.intent_id
        or not inserted_in_transaction(db, ConversationRun.__tablename__, post.run_id)
    ):
        raise _stale()
    # The dispatcher authenticated the decision before creating its successor. A new object
    # with the same IDs cannot transfer an answer, nor can the reference be replayed.
    transfer = db.info.pop(post, None)
    if transfer is None:
        raise _stale()
    transaction, interrupt_id, sealed, policy = transfer
    if transaction is not db.sync_session.get_transaction():
        raise _stale()
    run = await db.get_one(ConversationRun, post.run_id)
    if (
        context.run_id is None
        or run.parent_run_id != context.run_id
        or run.conversation_id != context.conversation_id
        or (run.agent_id, run.user_id, run.org_id, run.tenant_id)
        != (context.agent_id, context.user_id, context.org_id, context.tenant_id)
        or run.source != "resume"
        or run.status != "queued"
        or run.interrupt_id != interrupt_id
        or (run.metadata_json or {}).get("resumed_interrupt_ids") != [interrupt_id]
    ):
        raise _stale()
    run.metadata_json = {**(run.metadata_json or {}), ADMISSION_METADATA_KEY: policy.to_snapshot()}
    queued = await persist_direct_input(
        db,
        run=run,
        context=context,
        client_request_id=f"command:{run.id}",
        input_payload={"sealed": sealed},
        attachment_ids=[],
        checkpoint_id=None,
        source="resume",
    )
    queued.admission_policy_version = policy.version
    queued.admission_policy_snapshot = policy.to_snapshot()
    queued.admission_inspection_status = "not_required" if policy.mode == "off" else "complete"
    queued.admission_detector_version = None if policy.mode == "off" else policy.detector_version
    await db.flush()
    return queued


async def admit_room_resume(
    db: AsyncSession,
    context: RoomExecutionContext,
    *,
    assignment_id: UUID,
    conversation: Conversation,
) -> UUID:
    """Admit the decided continuation after the caller locked its room and claimed the slot."""
    from app.conversation_runs.inbox import post_to_inbox
    from app.services.agent_execution_acceptance import admit_room_resume_execution

    if (
        not isinstance(context, RoomExecutionContext)
        or not room_execution_preflight_current(db, context)
        or context.access != "execute"
        or context.assignment_id != assignment_id
        or conversation.source != ROOM_SOURCE
        or context.conversation_id != conversation.id
    ):
        raise _stale()
    intent, params = await waiting_room_answer(db, assignment_id)
    if isinstance(intent, ApprovalRequest):
        target = await room_context_for_approval(db, intent.id, actor=context, stage="resume")
    else:
        target = await room_context_for_question(db, intent.id, actor=context, stage="resume")
    if target.assignment_id != assignment_id or target.conversation_id != conversation.id:
        raise _stale()
    resume = build_resume_payload(params)
    if (
        target.run_id is None
        or target.run_id != intent.run_id
        or params.responses is None
        or [item.interrupt_id for item in resume.submitted] != [intent.interrupt_id]
    ):
        raise _stale()
    await prepare_resumed_conversation(
        db, conversation.id, target, resume, commit_policy_snapshot=False
    )
    parent = await db.get_one(ConversationRun, target.run_id)
    pending = await room_recording.room_checkpoint_interrupts(db, parent, target)
    slot = _submitted_slot(resume, pending)
    policy = await room_parent_admission_policy(db, target, parent.id)
    transfer: dict[str, Any] = {
        "respond": params.model_dump(mode="json", include={"responses"}, exclude_none=True),
        "room_slot_digest": service.digest([slot.interrupt_id, list(slot.namespace), slot.payload]),
    }
    if policy.surface == "room_text":
        if len(pending) != 1 or not supports_room_controls(target.control_version):
            raise _stale()
        if isinstance(intent, ApprovalRequest):
            from app.approvals.room_product_tool_resume import check_tool_resume_admission

            await check_tool_resume_admission(db, target, intent, slot, params, policy)
        else:
            decision = await room_questions.read_sealed_room_answer(db, intent, context=target)
            entry = await checked_question_answer(
                db, intent, slot, decision, policy, context=target
            )
            if params.responses != [entry]:
                raise _stale()
            transfer["room_answer_decision"] = decision
    accepted = await admit_room_resume_execution(db, target)
    run = await db.get_one(ConversationRun, accepted.run_id)
    post = RoomResumeInput(target, run.id, intent.id)
    sealed = await admit_private_delivery(
        db,
        commands.command_identity(
            target,
            run_id=run.id,
            conversation_id=conversation.id,
            source="resume",
            parent_run_id=parent.id,
            checkpoint_id=None,
        ),
        transfer,
    )
    db.info[post] = (db.sync_session.get_transaction(), intent.interrupt_id, sealed, policy)
    try:
        queued = (await post_to_inbox(db, post)).queued
    finally:
        db.info.pop(post, None)
    await bind_room_queue_run(db, target, run, input_id=queued.id)
    if isinstance(intent, ApprovalRequest):
        await room_waits.link_room_resume(db, intent.id, run.id)
    else:
        await room_questions.link_room_answer(db, intent.id, run.id)
    if policy.surface == "room_text":
        signed = transfer.get("room_answer_decision")
        if isinstance(signed, dict) and (signed.get("kind"), signed.get("action")) == (
            "connection",
            "cancel",
        ):
            # The native guard jumps straight to END. A cancelled connection must
            # never release supplemental text to this child or a later retry.
            await mark_followup_review(
                db, assignment_id=assignment_id, source_run_id=parent.id, placement="held"
            )
        else:
            await bind_held_supplements(db, target, run, parent, pending)
    if run.parent_run_id is None:
        raise _stale()
    await room_waits.retire_other_room_slots(db, assignment_id, run.parent_run_id)
    assignment = await db.get_one(RoomAssignment, assignment_id)
    assignment.queue_priority = 0
    await db.flush()
    child = await room_context_for_run(db, run.id, actor=context, input_id=queued.id)
    from app.conversation_runs.jobs import room_job_type
    from app.conversation_runs.site import runs_on_worker
    from app.services.conversation_run_queue_worker import _session_factory  # noqa: PLC2701

    job_type = room_job_type(
        queued.admission_detector_version,
        room_text=policy.surface == "room_text",
        control_version=child.control_version,
    )
    if await runs_on_worker(_session_factory(), job_type):
        await enqueue_run(db, child, run_id=run.id, input_id=queued.id)
    # In local execution mode the ordinary queue sweep launches claimed inputs after commit.
    return run.id


async def _resume_pair(
    db: AsyncSession, context: RoomExecutionContext
) -> tuple[ConversationRun, ConversationRun]:
    """A queue worker can already hold a status-only ORM instance for this run."""
    parent = aliased(ConversationRun)
    result = await db.execute(
        select(ConversationRun, parent)
        .join(parent, parent.id == ConversationRun.parent_run_id)
        .where(
            ConversationRun.id == context.run_id,
            ConversationRun.source == "resume",
            ConversationRun.run_source == context.attribution_source,
            ConversationRun.conversation_id == context.conversation_id,
            ConversationRun.agent_id == context.agent_id,
            private_scope_predicate(ConversationRun, context),
            parent.run_source == context.attribution_source,
            parent.conversation_id == context.conversation_id,
            parent.agent_id == context.agent_id,
            private_scope_predicate(parent, context),
        )
        .options(
            lazyload("*"),
            load_only(
                ConversationRun.source,
                ConversationRun.run_source,
                ConversationRun.parent_run_id,
                ConversationRun.conversation_id,
                ConversationRun.agent_id,
                ConversationRun.org_id,
                ConversationRun.tenant_id,
                ConversationRun.user_id,
                ConversationRun.status,
                ConversationRun.metadata_json,
            ),
            load_only(
                parent.conversation_id,
                parent.agent_id,
                parent.org_id,
                parent.tenant_id,
                parent.user_id,
                parent.status,
                parent.interrupt_id,
            ),
        )
    )
    pair = result.tuples().one_or_none()
    if pair is None:
        raise GateRejected(GateReason.INVALID_ADMISSION)
    return pair


async def verify_room_resume_input(
    db: AsyncSession, context: RoomExecutionContext, row: ConversationRunInput
) -> GatePolicy:
    """Check the exact linked answer and its inherited admission before a worker opens it."""
    if (
        not isinstance(context, RoomExecutionContext)
        or not room_execution_preflight_current(db, context)
        or context.access != "execute"
        or row.source != "resume"
        or row.status != "claimed"
        or (context.run_id, context.input_id, context.conversation_id)
        != (row.run_id, row.id, row.conversation_id)
        or row.run_id is None
        or row.user_id != context.user_id
        or row.agent_id != context.agent_id
        or row.client_request_id != f"command:{row.run_id}"
        or row.attachment_ids != []
        or row.checkpoint_id is not None
        or row.delivery_key is not None
        or row.sender_task_id is not None
        or row.sender_run_id is not None
        or row.sender_conversation_id is not None
        or not isinstance(row.input_payload, dict)
        or set(row.input_payload) != {"sealed"}
        or not isinstance(row.input_payload["sealed"], str)
        or not row.input_payload["sealed"]
    ):
        raise GateRejected(GateReason.INVALID_ADMISSION)
    run, parent = await _resume_pair(db, context)
    assignment = await db.get_one(RoomAssignment, context.assignment_id)
    await check_resumed_room_intent(db, run, parent, assignment)
    policy = await room_parent_admission_policy(db, context, parent.id)
    if policy != admission_policy_for_input(row, context) or policy != admission_policy_for_run(
        run.metadata_json, context.tenant_id
    ):
        raise GateRejected(GateReason.INVALID_ADMISSION)
    if policy.surface == "room_text" and (
        not supports_room_controls(context.control_version) or commands.is_legacy(run.metadata_json)
    ):
        raise GateRejected(GateReason.INVALID_ADMISSION)
    return policy


def _submitted_slot(
    resume: ResumePayload, pending: list[service.PendingInterrupt]
) -> service.PendingInterrupt:
    if len(resume.submitted) != 1:
        raise _stale()
    [submitted] = resume.submitted
    matches = [slot for slot in pending if slot.interrupt_id == submitted.interrupt_id]
    if len(matches) != 1:
        raise _stale()
    [slot] = matches
    if (
        validate_resume_payload(
            resume,
            [{"id": slot.interrupt_id, "ns": list(slot.namespace), "value": dict(slot.payload)}],
        )
        is not None
    ):
        raise _stale()
    return slot


async def prepare_room_resume_answer(
    db: AsyncSession,
    context: RoomExecutionContext,
    parent: ConversationRun,
    resume: ResumePayload,
    command: Mapping[str, Any],
) -> Any:
    """Check the physical checkpoint still contains the same reviewed input before execution."""
    if context.run_id is None:
        raise _stale()
    child, paused = await _resume_pair(db, context)
    if paused.id != parent.id:
        raise _stale()
    pending = await room_recording.room_resume_checkpoint_interrupts(db, child, paused, context)
    slot = _submitted_slot(resume, pending)
    if (
        not isinstance(command.get("respond"), dict)
        or set(command["respond"]) != {"responses"}
        or (child.metadata_json or {}).get("resumed_interrupt_ids")
        != [item.interrupt_id for item in resume.submitted]
        or command.get("room_slot_digest")
        != service.digest([slot.interrupt_id, list(slot.namespace), slot.payload])
    ):
        raise _stale()
    fields = {"respond", "room_slot_digest"}
    policy = await room_parent_admission_policy(db, context, parent.id)
    if policy.surface != "room_text":
        if set(command) != fields:
            raise _stale()
        return resume.input_payload
    if len(pending) != 1 or not supports_room_controls(context.control_version):
        raise _stale()

    return await CheckedRoomResume.from_checkpoint(
        db, context, child, paused, slot, command, policy
    )
