from __future__ import annotations

import re
import uuid
from collections.abc import Mapping
from enum import StrEnum
from typing import TYPE_CHECKING, Literal

from sqlalchemy.ext.asyncio import AsyncSession

from app.conversation_gate.policy import GateScope
from app.exceptions import AppError

if TYPE_CHECKING:
    from app.conversation_gate.ingress import Admitted


class GateReason(StrEnum):
    POLICY_BLOCKED = "CONVERSATION_GATE_POLICY_BLOCKED"
    PRIVATE_EDIT = "CONVERSATION_GATE_PRIVATE_EDIT"
    UNSUPPORTED_FIELD = "CONVERSATION_GATE_UNSUPPORTED_FIELD"
    LIMIT_EXCEEDED = "CONVERSATION_GATE_LIMIT_EXCEEDED"
    INVALID_ADMISSION = "CONVERSATION_GATE_INVALID_ADMISSION"
    DETECTOR_UNAVAILABLE = "CONVERSATION_GATE_DETECTOR_UNAVAILABLE"
    DIGEST_KEY_UNAVAILABLE = "CONVERSATION_GATE_DIGEST_KEY_UNAVAILABLE"
    TIMEOUT = "CONVERSATION_GATE_TIMEOUT"
    STALE_POLICY = "CONVERSATION_GATE_STALE_POLICY"
    ROLLOUT_PAUSED = "CONVERSATION_GATE_ROLLOUT_PAUSED"
    WORKER_INCOMPATIBLE = "CONVERSATION_GATE_WORKER_INCOMPATIBLE"


_RETRYABLE = frozenset(
    {
        GateReason.DETECTOR_UNAVAILABLE,
        GateReason.DIGEST_KEY_UNAVAILABLE,
        GateReason.TIMEOUT,
        GateReason.STALE_POLICY,
        GateReason.ROLLOUT_PAUSED,
        GateReason.WORKER_INCOMPATIBLE,
    }
)


_MESSAGES = {
    GateReason.PRIVATE_EDIT: "고친 내용에 개인정보가 있어 승인하지 않았습니다. "
    "개인정보를 빼고 다시 고쳐 주세요.",
}


class GateRejected(AppError):
    def __init__(self, reason: GateReason) -> None:
        if not isinstance(reason, GateReason):
            raise ValueError("Invalid gate reason")
        self.reason = reason
        retryable = self.reason in _RETRYABLE
        super().__init__(
            code=self.reason.value,
            message=_MESSAGES.get(
                self.reason,
                "보호 정책을 확인한 뒤 다시 시도해 주세요."
                if retryable
                else "보호 정책에 따라 처리할 수 없습니다.",
            ),
            status=503 if retryable else 422,
            details={"retryable": retryable},
        )


async def record_decision(
    db: AsyncSession, scope: GateScope, *, policy_version: str, reason: GateReason
) -> uuid.UUID:
    """Stage a body-free refusal in the caller's tenant-scoped transaction."""
    from app.services import audit_service

    if not re.fullmatch(r"[0-9a-f]{64}", policy_version):
        raise ValueError("Invalid policy version")
    if not isinstance(reason, GateReason):
        raise ValueError("Invalid gate reason")
    correlation = uuid.uuid4()
    await audit_service.record_event(
        db,
        action="conversation_gate.decision",
        actor_type="system",
        target_type="conversation",
        target_id=scope.conversation_id,
        owner_user_id=scope.user_id,
        tenant_id=scope.tenant_id,
        org_id=scope.org_id,
        reason_code=reason.value,
        outcome="failure" if reason in _RETRYABLE else "denied",
        request_id_override=str(correlation),
        metadata={"policy_version": policy_version},
    )
    return correlation


async def record_admitted_action(
    db: AsyncSession,
    admitted: Admitted,
    action: Literal["conversation.message_send", "conversation.run_steer_request"],
    *,
    run_id: uuid.UUID | None = None,
    extra: Mapping[str, str] | None = None,
    input_id: uuid.UUID | None = None,
) -> None:
    """The original headers, title and user profile are outside the protected audit contract.

    ``extra`` names the server work that sent the action (a tool connection wait). A row
    with observed counts is still stored as the gate's summary alone
    (``audit_service.sanitize_metadata``).
    """
    from app.services import audit_service

    scope = admitted.scope
    metadata: dict[str, object] = {
        **(extra or {}),
        "policy_version": admitted.policy_version,
        "decision": admitted.outcome,
    }
    if admitted.policy and (
        admitted.policy.mode == "observe"
        or any(action == "observe" for _, action in admitted.policy.entity_actions)
    ):
        metadata["observed_counts"] = dict(admitted.observed_counts)
    event = await audit_service.record_event(
        db,
        action=action,
        actor_type="user",
        actor_user_id=scope.user_id,
        owner_user_id=scope.user_id,
        target_owner_user_id=scope.user_id,
        target_type="conversation",
        target_id=scope.conversation_id,
        tenant_id=scope.tenant_id,
        org_id=scope.org_id,
        run_id=run_id,
        outcome="success",
        request_id_override=str(uuid.uuid4()),
        metadata=metadata,
    )
    if action == "conversation.message_send" and input_id and admitted.observed_counts:
        event.id = input_id
