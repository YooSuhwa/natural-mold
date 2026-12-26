"""Project one eligible, stored chat input for a fresh AG-UI retry."""

from __future__ import annotations

from dataclasses import dataclass
from typing import cast
from uuid import UUID

from fastapi import HTTPException
from pydantic import ValidationError
from sqlalchemy import and_, or_, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import load_only

from app.agent_runtime.message_utils import content_to_text
from app.authz.conversation_input_scope import conversation_input_parent
from app.authz.conversation_run_scope import owned_run_predicate, private_run_predicate
from app.authz.org_context import OrgContext
from app.authz.scoping import private_parent_scoped
from app.chat_recovery.model_attempts import AttemptStop
from app.chat_recovery.receipts import blocking_receipt_code
from app.conversation_gate.decisions import GateReason, GateRejected
from app.conversation_gate.policy import GatePolicy
from app.guardrails.pinning import admission_policy_for_input
from app.models.approval_request import ApprovalRequest
from app.models.conversation import INDEPENDENT_JOB_SOURCE, WORKFLOW_EDIT_SOURCE, Conversation
from app.models.conversation_run import ConversationRun, ConversationRunToolReceipt
from app.models.conversation_run_input import ConversationRunInput, JsonValue
from app.schemas.chat_resource_context import (
    INTERNAL_RESOURCE_CONTEXT_KEY,
    PUBLIC_RESOURCE_CONTEXT_KEY,
)
from app.schemas.conversation_graph_input import OMITTED_MEDIA_KEY
from app.services.ag_ui_queue_branch import bound_ag_ui_input
from app.services.ag_ui_queue_edit import validate_ag_ui_queue_delivery
from app.services.ag_ui_request_digest import ag_ui_request_digest
from app.services.ag_ui_start_input import start_message_id, validate_chat_text
from app.services.chat_resource_context_payload import public_resource_context_from_payload
from app.services.conversation_run_queue_mutations import (
    queue_input_not_found,
    require_queue_executable,
    require_unprotected_input,
)
from app.services.conversation_run_queue_payload import validate_queue_input_payload
from app.services.partial_model_output import (
    PARTIAL_OUTPUT_KEY,
    PARTIAL_STREAM_ERROR,
    PartialOutput,
)

_REVIEW_REQUIRED = {
    "skill_save_pending",
    "skill_provider_unknown",
    "recovery_effect_unconfirmed",
    "recovery_steer_unconfirmed",
    "recovery_output_started",
    AttemptStop.LIMIT,
    AttemptStop.UNPROVEN,
}


def _retry_conflict() -> HTTPException:
    return HTTPException(409, "This input cannot be retried as a new chat turn")


def _retry_payload(
    queued: ConversationRunInput, public_run_id: str, *, omitted: bool, protected: bool = False
) -> tuple[dict[str, JsonValue], list[UUID]]:
    stored = queued.input_payload
    if not isinstance(stored, dict):
        raise _retry_conflict()
    messages = stored.get("messages")
    last = messages[-1] if isinstance(messages, list) and messages else None
    if not isinstance(last, dict) or last.get("role", last.get("type")) not in ("user", "human"):
        raise _retry_conflict()
    if last.get("subagentRunId") is not None or last.get("subagent_run_id") is not None:
        raise _retry_conflict()
    content = last.get("content")
    if not isinstance(content, (str, list)):
        raise _retry_conflict()
    text = content_to_text(content)
    validate_chat_text(text)
    raw_ids = queued.attachment_ids
    if not isinstance(raw_ids, list) or not all(isinstance(value, str) for value in raw_ids):
        raise _retry_conflict()
    try:
        uploads = list(dict.fromkeys(UUID(value) for value in raw_ids))
    except ValueError as exc:
        raise _retry_conflict() from exc
    refs = public_resource_context_from_payload(stored)
    if not text.strip() and not uploads and not refs and not omitted:
        raise _retry_conflict()

    stored_id = last.get("id")
    message_id = stored_id if isinstance(stored_id, str) and stored_id else str(queued.id)
    payload: dict[str, JsonValue] = {
        "messages": [
            {
                "id": start_message_id(
                    queued.conversation_id, public_run_id, message_id, protected=protected
                ),
                "role": "user",
                "content": text,
                **({"additional_kwargs": {OMITTED_MEDIA_KEY: True}} if omitted else {}),
            }
        ]
    }
    if refs:
        payload[PUBLIC_RESOURCE_CONTEXT_KEY] = [
            cast("dict[str, JsonValue]", dict(ref)) for ref in refs
        ]
    return validate_queue_input_payload(payload), uploads


async def _text_only_partial(db: AsyncSession, run_id: UUID, partial: object) -> bool:
    """A fresh user turn must never repeat an approved or dispatched action."""
    try:
        output = PartialOutput.model_validate(partial)
    except ValidationError:
        return False
    if output.truncated or output.tools or not output.text.strip():
        return False
    receipt = select(ConversationRunToolReceipt.run_id).where(
        ConversationRunToolReceipt.run_id == run_id
    )
    approval = select(ApprovalRequest.id).where(
        or_(ApprovalRequest.run_id == run_id, ApprovalRequest.resumed_run_id == run_id)
    )
    return not await db.scalar(select(or_(receipt.exists(), approval.exists())))


async def _eligible_retry_input(
    db: AsyncSession,
    *,
    context: OrgContext,
    conversation_id: UUID,
    agent_id: UUID,
    input_id: UUID,
    require_receipt: bool = False,
    recheck: bool = False,
    manual_retry: bool = False,
) -> ConversationRunInput:
    latest_run = (
        select(ConversationRun.id)
        .where(ConversationRun.conversation_id == conversation_id, private_run_predicate(context))
        .order_by(ConversationRun.created_at.desc(), ConversationRun.id.desc())
        .limit(1)
        .correlate(None)
        .scalar_subquery()
    )
    eligibility = (
        await db.execute(
            private_parent_scoped(
                select(
                    ConversationRun.id,
                    ConversationRun.status,
                    ConversationRun.is_active,
                    ConversationRun.source,
                    ConversationRun.run_source,
                    ConversationRun.error_code,
                    ConversationRun.metadata_json[PARTIAL_OUTPUT_KEY],
                    ConversationRun.parent_run_id,
                )
                .select_from(ConversationRunInput)
                .join(ConversationRun, ConversationRun.id == ConversationRunInput.run_id)
                .where(
                    ConversationRunInput.id == input_id,
                    ConversationRunInput.conversation_id == conversation_id,
                    ConversationRunInput.agent_id == agent_id,
                    ConversationRun.id == latest_run,
                    owned_run_predicate(context),
                    ConversationRun.conversation_id == ConversationRunInput.conversation_id,
                    ConversationRun.agent_id == ConversationRunInput.agent_id,
                    or_(
                        and_(
                            ConversationRun.org_id == context.org_id,
                            ConversationRun.tenant_id == context.tenant_id,
                        ),
                        and_(ConversationRun.org_id.is_(None), ConversationRun.tenant_id.is_(None)),
                    ),
                ),
                conversation_input_parent(),
                context,
            )
        )
    ).one_or_none()
    if eligibility is None:
        raise queue_input_not_found()
    run_id, status, active, source, attribution, error, partial, parent_run_id = eligibility
    if (
        status != "failed"
        or active
        or source != "chat"
        or attribution not in (None, "CHAT")
        or error in _REVIEW_REQUIRED
        or partial is not None
        and error != PARTIAL_STREAM_ERROR
        or await blocking_receipt_code(db, run_id) == "recovery_effect_unconfirmed"
    ):
        raise _retry_conflict()
    if error == PARTIAL_STREAM_ERROR and (
        not manual_retry
        or parent_run_id is not None
        or not await _text_only_partial(db, run_id, partial)
    ):
        raise _retry_conflict()
    statement = select(ConversationRunInput).where(
        ConversationRunInput.id == input_id,
        ConversationRunInput.run_id == run_id,
        ConversationRunInput.source == "chat",
        bound_ag_ui_input(context, conversation_id, input_id)
        if require_receipt
        else or_(
            ConversationRunInput.checkpoint_id.is_(None),
            bound_ag_ui_input(context, conversation_id, input_id),
        ),
        ConversationRunInput.status.in_(("claimed", "failed")),
    )
    if recheck:
        statement = statement.options(
            load_only(
                ConversationRunInput.run_id,
                ConversationRunInput.revision,
                ConversationRunInput.web_change_id,
                ConversationRunInput.input_payload,
                ConversationRunInput.attachment_ids,
                ConversationRunInput.admission_policy_version,
                ConversationRunInput.admission_inspection_status,
                ConversationRunInput.admission_detector_version,
                raiseload=True,
            )
        )
    queued = await db.scalar(
        private_parent_scoped(statement, conversation_input_parent(), context).execution_options(
            populate_existing=True
        )
    )
    if queued is None:
        raise _retry_conflict()
    return queued


async def retry_eligible(
    db: AsyncSession, *, context: OrgContext, conversation_id: UUID, agent_id: UUID, input_id: UUID
) -> bool:
    """Whether the failed input could be retried as a new chat turn now: the retry start's
    eligibility (``_eligible_retry_input``) as a check, without locking anything."""
    try:
        await _eligible_retry_input(
            db,
            context=context,
            conversation_id=conversation_id,
            agent_id=agent_id,
            input_id=input_id,
        )
    except HTTPException:
        return False
    return True


async def load_retry_start(
    db: AsyncSession,
    *,
    context: OrgContext,
    conversation: Conversation,
    input_id: UUID,
    public_run_id: str,
) -> tuple[dict[str, JsonValue], list[UUID]]:
    """Resolve the UI's most recent failed turn under the admission transaction."""
    agent_id = await require_queue_executable(db, conversation.id, context)
    if conversation.source == INDEPENDENT_JOB_SOURCE:
        raise _retry_conflict()
    queued = await _eligible_retry_input(
        db,
        context=context,
        conversation_id=conversation.id,
        agent_id=agent_id,
        input_id=input_id,
        manual_retry=True,
    )
    await require_unprotected_input(db, queued, context)
    omitted = await validate_ag_ui_queue_delivery(
        db, context, queued, conversation_source=conversation.source
    )
    payload, uploads = _retry_payload(queued, public_run_id, omitted=omitted)
    if conversation.source == WORKFLOW_EDIT_SOURCE:
        from app.services.workflow_editor_conversation import require_workflow_editor
        from app.workflows.service import stale_draft

        workflow = await require_workflow_editor(db, conversation, context)
        revision = queued.input_payload.get("workflow_revision")
        if revision != workflow.draft_revision:
            raise stale_draft(workflow.draft_revision)
        payload["workflow_revision"] = revision
    return payload, uploads


@dataclass(frozen=True, slots=True)
class CheckedRetrySource:
    input_id: UUID
    digest: str

    @classmethod
    def from_input(cls, row: ConversationRunInput) -> CheckedRetrySource:
        digest = ag_ui_request_digest(
            [
                str(row.run_id),
                row.revision,
                str(row.web_change_id),
                row.admission_policy_version,
                row.admission_inspection_status,
                row.admission_detector_version,
                row.input_payload,
                row.attachment_ids,
            ]
        )
        return cls(row.id, digest)


async def historical_retry_policy(
    db: AsyncSession, context: OrgContext, conversation_id: UUID, input_id: UUID
) -> GatePolicy | None:
    """Identify a governed copy when company intake has stopped, without loading its body."""
    statement = private_parent_scoped(
        select(ConversationRunInput)
        .where(
            ConversationRunInput.id == input_id,
            ConversationRunInput.conversation_id == conversation_id,
            ConversationRunInput.admission_inspection_status == "complete",
            bound_ag_ui_input(context, conversation_id, input_id),
        )
        .options(
            load_only(
                ConversationRunInput.user_id,
                ConversationRunInput.admission_policy_version,
                ConversationRunInput.admission_inspection_status,
                ConversationRunInput.admission_detector_version,
                ConversationRunInput.admission_policy_snapshot,
                raiseload=True,
            )
        ),
        conversation_input_parent(),
        context,
    )
    row = await db.scalar(statement.execution_options(populate_existing=True))
    return admission_policy_for_input(row, context) if row is not None else None


async def read_protected_retry(
    db: AsyncSession,
    context: OrgContext,
    conversation_id: UUID,
    agent_id: UUID,
    input_id: UUID,
    public_run_id: str,
) -> tuple[dict[str, JsonValue], CheckedRetrySource, GatePolicy, list[UUID]]:
    """Read a receipt-bound text input and validate its original policy before reinspection."""
    queued = await _eligible_retry_input(
        db,
        context=context,
        conversation_id=conversation_id,
        agent_id=agent_id,
        input_id=input_id,
        require_receipt=True,
        manual_retry=True,
    )
    prior = admission_policy_for_input(queued, context)
    if prior is None:
        raise GateRejected(GateReason.ROLLOUT_PAUSED)
    if queued.web_change_id:
        from app.conversation_gate.web_delivery import verify_queue_delivery

        await verify_queue_delivery(db, context, queued, prior, retry=True)
    if not isinstance(queued.input_payload, dict) or set(queued.input_payload) - {
        "messages",
        INTERNAL_RESOURCE_CONTEXT_KEY,
    }:
        raise GateRejected(GateReason.UNSUPPORTED_FIELD)
    if await validate_ag_ui_queue_delivery(db, context, queued):
        raise GateRejected(GateReason.UNSUPPORTED_FIELD)
    payload, uploads = _retry_payload(queued, public_run_id, omitted=False, protected=True)
    if INTERNAL_RESOURCE_CONTEXT_KEY in queued.input_payload:
        payload.pop(PUBLIC_RESOURCE_CONTEXT_KEY, None)
        payload[INTERNAL_RESOURCE_CONTEXT_KEY] = queued.input_payload[INTERNAL_RESOURCE_CONTEXT_KEY]
    return payload, CheckedRetrySource.from_input(queued), prior, uploads


async def recheck_protected_retry(
    db: AsyncSession,
    context: OrgContext,
    conversation_id: UUID,
    agent_id: UUID,
    source: CheckedRetrySource,
) -> None:
    """The execution prefix now holds the owner, agent and conversation until commit."""
    queued = await _eligible_retry_input(
        db,
        context=context,
        conversation_id=conversation_id,
        agent_id=agent_id,
        input_id=source.input_id,
        require_receipt=True,
        manual_retry=True,
        recheck=True,
    )
    if CheckedRetrySource.from_input(queued) != source:
        raise _retry_conflict()
