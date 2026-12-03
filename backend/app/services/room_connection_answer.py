"""Carry the requester's finite connection decision to the same native guard slot."""

from collections.abc import Mapping
from hmac import compare_digest
from uuid import UUID

from pydantic import ValidationError
from sqlalchemy.ext.asyncio import AsyncSession

from app.approvals.room_native_connection import product_connection, require_product_connection
from app.approvals.room_questions import _response
from app.approvals.service import PendingInterrupt
from app.authz.room_execution_context import RoomExecutionContext
from app.conversation_gate.decisions import GateReason, GateRejected
from app.conversation_gate.room_delivery import room_policy_semantic_digest
from app.guardrails.pinning import admission_policy_for_run
from app.models.conversation_run import ConversationRun
from app.models.room_journal import RoomCommandReceipt
from app.models.room_work_wait import RoomQuestionWait
from app.schemas.conversation_resume import InputRespondEntry
from app.schemas.room_connection_answer import RoomConnectionAnswer
from app.services.room_answer_source import stale_answer
from app.services.room_journal import command_digests


def connection_answer_fields(
    answer: RoomConnectionAnswer, interrupt: PendingInterrupt
) -> dict[str, object]:
    if answer.attempt != product_connection(interrupt).attempt:
        raise stale_answer()
    return {"action": answer.action, "attempt": answer.attempt}


async def verify_connection_answer(
    db: AsyncSession,
    wait: RoomQuestionWait,
    interrupt: PendingInterrupt,
    receipt: RoomCommandReceipt,
    period: UUID,
    decision: Mapping[str, object],
    *,
    context: RoomExecutionContext,
) -> InputRespondEntry:
    # Bind the finite choice to its original command. Sharing an attempt number
    # across different native slots does not make their choices interchangeable.
    try:
        answer = RoomConnectionAnswer.model_validate(
            {key: decision.get(key) for key in ("kind", "action", "attempt")}
        )
    except ValidationError:
        raise GateRejected(GateReason.INVALID_ADMISSION) from None
    if (
        (context.user_id, context.member_period_id, context.assignment_id, context.request_id)
        != (wait.target_user_id, period, wait.assignment_id, wait.request_id)
        or wait.kind != "connection"
        or wait.interrupt_id != interrupt.interrupt_id
        or not receipt.digest_version.startswith("tenant-hmac-v1:")
    ):
        raise GateRejected(GateReason.INVALID_ADMISSION)
    payload = {
        "operation": "room_answer",
        "clientRequestId": str(receipt.command_id),
        "assignmentId": str(wait.assignment_id),
        "waitId": str(wait.id),
        "answerToken": decision.get("token"),
        "answer": answer.model_dump(mode="json"),
    }
    signed = command_digests(
        context,
        room_id=wait.room_id,
        command_id=receipt.command_id,
        operation="room_answer",
        payload=payload,
        member_period_id=period,
    )
    if not compare_digest(receipt.request_digest, signed.select(receipt.digest_version)[1]):
        raise GateRejected(GateReason.INVALID_ADMISSION)
    parent = await db.get_one(ConversationRun, wait.run_id)
    policy = admission_policy_for_run(parent.metadata_json, context.tenant_id)
    if (
        policy is None
        or decision.get("semantics") != room_policy_semantic_digest(policy)
        or decision.get("detector") != policy.detector_version
    ):
        raise GateRejected(GateReason.INVALID_ADMISSION)
    slot = await require_product_connection(db, context, parent, interrupt, policy)
    connection_answer_fields(answer, slot)
    return _response(slot, answer.action, answer.attempt)
