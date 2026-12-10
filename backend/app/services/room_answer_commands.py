"""First-store admission and one-time resolution of a native Room question."""

from dataclasses import dataclass
from hmac import compare_digest
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from app.approvals.inbox import InboxError
from app.approvals.room_questions import _answer, _slot_digest
from app.authz.org_context import OrgContext
from app.authz.service import AuthzService
from app.conversation_gate.decisions import GateReason, GateRejected
from app.conversation_gate.policy import GatePolicy
from app.conversation_gate.room_delivery import room_policy_semantic_digest
from app.conversation_gate.room_text import (
    AdmittedRoomText,
    admitted_room_text,
    admitted_room_text_digest,
    inspect_room_text,
    recheck_room_policy,
    require_room_text_workers,
)
from app.models.room_journal import RoomCommandReceipt
from app.schemas.room_answer_command import RoomAnswer, RoomMultipleOptionsAnswer, RoomOptionAnswer
from app.schemas.room_connection_answer import RoomConnectionAnswer
from app.services.room_answer_options import check_option_display, option_label
from app.services.room_answer_proof import answer_text_scope
from app.services.room_answer_source import answer_secrets, answer_source, stale_answer


@dataclass(frozen=True, slots=True)
class PreparedRoomAnswer:
    policy: GatePolicy
    proof: AdmittedRoomText | None


async def prepare_room_answer(
    db: AsyncSession,
    actor: OrgContext,
    authz: AuthzService,
    room_id: UUID,
    command: RoomAnswer,
    *,
    command_digest: str,
) -> PreparedRoomAnswer:
    source = await answer_source(db, actor, authz, room_id, command.assignment_id, command.wait_id)
    if not compare_digest(command.answer_token, source.slot.token) or not source.slot.accepts(
        command.answer.kind
    ):
        raise stale_answer()
    target = source.target
    if isinstance(command.answer, RoomConnectionAnswer):
        from app.services.room_connection_answer import connection_answer_fields

        connection_answer_fields(command.answer, source.interrupt)
        await db.rollback()
        await require_room_text_workers()
        return PreparedRoomAnswer(source.policy, None)
    scope = answer_text_scope(
        target.wait,
        target.period_id,
        target.assignment.attempt_no,
        command.client_request_id,
        command_digest,
        custom_option_text=source.slot.kind in ("option", "options")
        and command.answer.kind == "text",
    )
    secrets: tuple[str, ...] = ()
    if source.slot.kind in ("option", "options"):
        secrets = await answer_secrets(db, target.assignment.agent_id, target.wait.conversation_id)
    if isinstance(command.answer, RoomOptionAnswer):
        text = option_label(source.slot, command.answer.option_index)
    elif isinstance(command.answer, RoomMultipleOptionsAnswer):
        from app.services.room_answer_options import selected_labels

        text = selected_labels(source.slot, command.answer.option_indices)
    else:
        text = command.answer.text
    await db.rollback()
    await require_room_text_workers()
    if source.slot.kind in ("option", "options"):
        await check_option_display(source.slot, source.policy, secrets)
    proof = await inspect_room_text(scope, source.policy, text)
    if command.answer.kind in ("option", "options") and proof.text != text:
        raise GateRejected(GateReason.POLICY_BLOCKED)
    return PreparedRoomAnswer(source.policy, proof)


async def apply_room_answer(
    db: AsyncSession,
    actor: OrgContext,
    authz: AuthzService,
    room_id: UUID,
    command: RoomAnswer,
    prepared: PreparedRoomAnswer,
    receipt: RoomCommandReceipt,
) -> dict[str, object]:
    source = await answer_source(db, actor, authz, room_id, command.assignment_id, command.wait_id)
    target = source.target
    if (
        not compare_digest(command.answer_token, source.slot.token)
        or prepared.policy.version != source.policy.version
        or not source.slot.accepts(command.answer.kind)
    ):
        raise stale_answer()
    await recheck_room_policy(db, actor.tenant_id, prepared.policy)
    fields: dict[str, object] = {
        "type": "room_answer",
        "kind": command.answer.kind,
        "receiptId": str(receipt.id),
        "policy": source.policy.version,
        "detector": source.policy.detector_version,
        "semantics": room_policy_semantic_digest(source.policy),
        "token": source.slot.token,
        "slot": _slot_digest(source.interrupt),
    }
    if isinstance(command.answer, RoomConnectionAnswer):
        from app.services.room_connection_answer import connection_answer_fields

        fields.update(connection_answer_fields(command.answer, source.interrupt))
    else:
        if prepared.proof is None:
            raise GateRejected(GateReason.INVALID_ADMISSION)
        scope = answer_text_scope(
            target.wait,
            target.period_id,
            target.assignment.attempt_no,
            receipt.command_id,
            receipt.request_digest,
            custom_option_text=source.slot.kind in ("option", "options")
            and command.answer.kind == "text",
        )
        fields["text"] = await admitted_room_text(db, scope, prepared.proof)
        fields["digest"] = admitted_room_text_digest(scope, prepared.proof)
        if isinstance(command.answer, RoomOptionAnswer):
            fields["optionIndex"] = command.answer.option_index
        elif isinstance(command.answer, RoomMultipleOptionsAnswer):
            fields["optionIndices"] = command.answer.option_indices
    try:
        await _answer(
            db,
            target.wait.id,
            actor,
            "connection" if isinstance(command.answer, RoomConnectionAnswer) else "question",
            fields,
        )
    except InboxError as exc:
        raise exc.as_app_error() from None
    return {
        "waitId": str(target.wait.id),
        "requestId": str(target.wait.request_id),
        "assignmentId": str(target.wait.assignment_id),
        "taskId": str(target.wait.task_id),
    }
