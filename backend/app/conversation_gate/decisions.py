from __future__ import annotations

import re
import uuid
from enum import StrEnum

from sqlalchemy.ext.asyncio import AsyncSession

from app.conversation_gate.policy import GateScope
from app.exceptions import AppError
from app.services import audit_service


class GateReason(StrEnum):
    POLICY_BLOCKED = "CONVERSATION_GATE_POLICY_BLOCKED"
    UNSUPPORTED_FIELD = "CONVERSATION_GATE_UNSUPPORTED_FIELD"
    LIMIT_EXCEEDED = "CONVERSATION_GATE_LIMIT_EXCEEDED"
    INVALID_ADMISSION = "CONVERSATION_GATE_INVALID_ADMISSION"
    DETECTOR_UNAVAILABLE = "CONVERSATION_GATE_DETECTOR_UNAVAILABLE"
    DIGEST_KEY_UNAVAILABLE = "CONVERSATION_GATE_DIGEST_KEY_UNAVAILABLE"
    TIMEOUT = "CONVERSATION_GATE_TIMEOUT"
    STALE_POLICY = "CONVERSATION_GATE_STALE_POLICY"


_RETRYABLE = frozenset(
    {
        GateReason.DETECTOR_UNAVAILABLE,
        GateReason.DIGEST_KEY_UNAVAILABLE,
        GateReason.TIMEOUT,
        GateReason.STALE_POLICY,
    }
)


class GateRejected(AppError):
    def __init__(self, reason: GateReason) -> None:
        if not isinstance(reason, GateReason):
            raise ValueError("Invalid gate reason")
        self.reason = reason
        retryable = self.reason in _RETRYABLE
        super().__init__(
            code=self.reason.value,
            message="보호 정책을 확인한 뒤 다시 시도해 주세요."
            if retryable
            else "보호 정책에 따라 처리할 수 없습니다.",
            status=503 if retryable else 422,
            details={"retryable": retryable},
        )


async def record_decision(
    db: AsyncSession, scope: GateScope, *, policy_version: str, reason: GateReason
) -> uuid.UUID:
    """Stage a body-free refusal in the caller's tenant-scoped transaction."""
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
