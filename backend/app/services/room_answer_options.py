"""Bind selected labels to their checked display and immutable command receipt."""

from collections.abc import Mapping
from hmac import compare_digest
from typing import TYPE_CHECKING
from uuid import UUID

from app.agent_runtime.protocol_egress import project_and_redact_protocol_data
from app.authz.org_context import OrgContext
from app.conversation_gate.decisions import GateReason, GateRejected
from app.conversation_gate.ingress import is_private_egress_identifier
from app.conversation_gate.policy import GatePolicy
from app.conversation_gate.stream_text import checked_message_text
from app.models.room_journal import RoomCommandReceipt
from app.models.room_work_wait import RoomQuestionWait
from app.services.room_journal import command_digests

if TYPE_CHECKING:
    from app.services.room_answer_source import RoomAnswerSlot


def option_label(slot: "RoomAnswerSlot", index: object) -> str:
    if slot.kind not in ("option", "options") or type(index) is not int:
        raise GateRejected(GateReason.UNSUPPORTED_FIELD)
    for position, label in slot.options:
        if position == index:
            return label
    raise GateRejected(GateReason.UNSUPPORTED_FIELD)


def selected_labels(slot: "RoomAnswerSlot", indices: object) -> str:
    bounds = slot.selection_range
    if (
        bounds is None
        or type(indices) is not list
        or not bounds[0] <= len(indices) <= bounds[1]
        or any(type(index) is not int for index in indices)
        or len(set(indices)) != len(indices)
    ):
        raise GateRejected(GateReason.UNSUPPORTED_FIELD)
    return "\n".join(option_label(slot, index) for index in sorted(indices))


def require_visible_options(slot: "RoomAnswerSlot", secrets: tuple[str, ...]) -> None:
    labels = [label for _, label in slot.options]
    if slot.prompt is None or len(set(labels)) != len(labels):
        raise GateRejected(GateReason.UNSUPPORTED_FIELD)
    for value in (slot.prompt, *labels):
        if is_private_egress_identifier(value) or value != project_and_redact_protocol_data(
            "messages", value, secret_values=secrets
        ):
            raise GateRejected(GateReason.POLICY_BLOCKED)


async def check_option_display(
    slot: "RoomAnswerSlot", policy: GatePolicy, secrets: tuple[str, ...]
) -> None:
    require_visible_options(slot, secrets)
    for _, label in slot.options:
        if label != await checked_message_text(policy, label, direction="egress", secrets=secrets):
            raise GateRejected(GateReason.POLICY_BLOCKED)
    if slot.prompt != await checked_message_text(
        policy, slot.prompt or "", direction="egress", secrets=secrets
    ):
        raise GateRejected(GateReason.POLICY_BLOCKED)


def verify_option_receipt(
    wait: RoomQuestionWait,
    slot: "RoomAnswerSlot",
    receipt: RoomCommandReceipt,
    period: UUID,
    decision: Mapping[str, object],
) -> None:
    # Reconstruct the whole submitted structured request, including its zero-based
    # index and display token, without recovering any original user text.
    if slot.kind == "options":
        indices = decision.get("optionIndices")
        label = selected_labels(slot, indices)
        answer = {"kind": "options", "optionIndices": indices}
    else:
        index = decision.get("optionIndex")
        label = option_label(slot, index)
        answer = {"kind": "option", "optionIndex": index}
    if label != decision.get("text"):
        raise GateRejected(GateReason.INVALID_ADMISSION)
    canonical = {
        "clientRequestId": str(receipt.command_id),
        "operation": "room_answer",
        "assignmentId": str(wait.assignment_id),
        "waitId": str(wait.id),
        "answerToken": slot.token,
        "answer": answer,
    }
    digests = command_digests(
        OrgContext(org_id=wait.org_id, tenant_id=wait.tenant_id, user_id=wait.target_user_id),
        room_id=wait.room_id,
        command_id=receipt.command_id,
        operation="room_answer",
        member_period_id=period,
        payload=canonical,
    )
    if not compare_digest(digests.select(receipt.digest_version)[1], receipt.request_digest):
        raise GateRejected(GateReason.INVALID_ADMISSION)
