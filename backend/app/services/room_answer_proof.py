"""Verify the requester, input policy and exact native response when a Room run resumes."""

from collections.abc import Mapping
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.approvals import service
from app.authz.execution_transaction_tracker import inserted_in_transaction
from app.authz.room_execution_context import RoomExecutionContext
from app.conversation_gate.decisions import GateReason, GateRejected
from app.conversation_gate.policy import read_room_publication_policy
from app.conversation_gate.room_delivery import room_policy_semantic_digest
from app.conversation_gate.room_text import RoomTextScope, verify_room_text_digest
from app.models.room_journal import RoomCommandReceipt
from app.models.room_work import RoomAssignment, RoomRequest
from app.models.room_work_wait import RoomQuestionWait
from app.schemas.conversation_resume import InputRespondEntry
from app.services.ag_ui_request_digest import ag_ui_request_digest
from app.services.conversation_resume_decisions import decision_problem


def answer_text_scope(
    wait: RoomQuestionWait,
    period_id: UUID,
    attempt: int,
    command_id: UUID,
    command_digest: str,
    *,
    custom_option_text: bool = False,
) -> RoomTextScope:
    # Distinguish typed answers on a choice prompt from its existing choice receipts.
    if custom_option_text:
        command_digest = ag_ui_request_digest(["room.answer.option-text.v1", command_digest])
    return RoomTextScope(
        tenant_id=wait.tenant_id,
        org_id=wait.org_id,
        room_id=wait.room_id,
        actor_user_id=wait.target_user_id,
        member_period_id=period_id,
        command_id=command_id,
        command_digest=command_digest,
        operation="answer",
        target_id=wait.id,
        target_version=attempt,
        request_id=wait.request_id,
        assignment_id=wait.assignment_id,
        interrupt_id=wait.interrupt_id,
        audience="requester",
    )


def _invalid() -> GateRejected:
    return GateRejected(GateReason.INVALID_ADMISSION)


async def verify_room_answer_decision(
    db: AsyncSession,
    wait: RoomQuestionWait,
    interrupt: service.PendingInterrupt,
    decision: Mapping[str, object],
    *,
    context: RoomExecutionContext | None = None,
) -> InputRespondEntry:
    from app.approvals.room_questions import _slot_digest
    from app.services.room_answer_source import _field_shape, answer_secrets

    if decision.get("type") != "room_answer" or decision.get("slot") != _slot_digest(interrupt):
        raise _invalid()
    receipt_id = decision.get("receiptId")
    if not isinstance(receipt_id, str):
        raise _invalid()
    try:
        receipt_uuid = UUID(receipt_id)
    except ValueError:
        raise _invalid() from None
    query = (
        select(
            RoomCommandReceipt,
            RoomRequest.member_period_id,
            RoomAssignment.attempt_no,
            RoomAssignment.agent_id,
        )
        .select_from(RoomCommandReceipt)
        .join(RoomRequest, RoomRequest.id == wait.request_id)
        .join(RoomAssignment, RoomAssignment.request_id == RoomRequest.id)
        .where(
            RoomCommandReceipt.id == receipt_uuid,
            RoomCommandReceipt.operation == "room_answer",
            RoomCommandReceipt.room_id == wait.room_id,
            RoomCommandReceipt.tenant_id == wait.tenant_id,
            RoomCommandReceipt.org_id == wait.org_id,
            RoomCommandReceipt.actor_user_id == wait.target_user_id,
            RoomCommandReceipt.member_period_id == RoomRequest.member_period_id,
            RoomAssignment.id == wait.assignment_id,
            RoomAssignment.task_id == wait.task_id,
            RoomRequest.requester_user_id == wait.target_user_id,
            RoomRequest.room_id == wait.room_id,
        )
    )
    row = (await db.execute(query)).tuples().one_or_none()
    if row is None or interrupt.interrupt_id != wait.interrupt_id:
        raise _invalid()
    receipt, period, attempt, agent_id = row
    accepted = {
        "waitId": str(wait.id),
        "taskId": str(wait.task_id),
        "requestId": str(wait.request_id),
        "assignmentId": str(wait.assignment_id),
    }
    if not receipt.digest_version.startswith("tenant-hmac-v1:"):
        raise _invalid()
    if receipt.result != accepted and not (
        receipt.result is None
        and inserted_in_transaction(db, RoomCommandReceipt.__tablename__, receipt.id)
    ):
        raise _invalid()
    token, kind, version = decision.get("token"), decision.get("kind"), decision.get("policy")
    if not isinstance(token, str) or not isinstance(version, str):
        raise _invalid()
    shape = _field_shape(wait.kind, interrupt, token)
    live = await read_room_publication_policy(db, wait.tenant_id)
    semantics = room_policy_semantic_digest(live)
    if (
        not shape.accepts(kind)
        or live.mode == "enforce"
        or (live.mode == "observe" and live.minimums)
        or decision.get("semantics") != semantics
        or decision.get("detector") != live.detector_version
    ):
        raise GateRejected(GateReason.STALE_POLICY)
    common = {"type", "slot", "receiptId", "policy", "semantics", "detector", "kind", "token"}
    if kind == "connection":
        from app.services.room_connection_answer import verify_connection_answer

        if decision.keys() != common | {"action", "attempt"} or context is None:
            raise _invalid()
        return await verify_connection_answer(
            db, wait, interrupt, receipt, period, decision, context=context
        )
    expected = common | {"text", "digest"}
    if shape.kind in ("option", "options"):
        from app.services.room_answer_options import require_visible_options

        require_visible_options(shape, await answer_secrets(db, agent_id, wait.conversation_id))
    if kind in ("option", "options"):
        from app.services.room_answer_options import verify_option_receipt

        expected.add("optionIndex" if kind == "option" else "optionIndices")
        verify_option_receipt(wait, shape, receipt, period, decision)
    elif kind != "text":
        raise _invalid()
    text, digest = decision.get("text"), decision.get("digest")
    if decision.keys() != expected or not isinstance(text, str) or not isinstance(digest, str):
        raise _invalid()
    scope = answer_text_scope(
        wait,
        period,
        attempt,
        receipt.command_id,
        receipt.request_digest,
        custom_option_text=shape.kind in ("option", "options") and kind == "text",
    )
    verify_room_text_digest(
        scope,
        text=text,
        policy_version=version,
        detector=live.detector_version,
        semantic_digest=semantics,
        digest=digest,
    )
    response = {"decisions": [{"type": "respond", "message": text}]}
    if decision_problem(response, interrupt.payload) is not None:
        raise _invalid()
    return InputRespondEntry(
        interrupt_id=interrupt.interrupt_id,
        namespace=list(interrupt.namespace),
        response=response,
    )
