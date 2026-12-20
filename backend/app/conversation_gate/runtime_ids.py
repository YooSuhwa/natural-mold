"""Issue runtime-owned identities that remain unambiguous at later privacy boundaries."""

import re
from uuid import UUID, uuid4

from app.conversation_gate.decisions import GateReason, GateRejected
from app.exceptions import AppError


def unambiguous_uuid(value: UUID) -> bool:
    return re.search(r"[0-9]{5}", value.hex) is None


def new_model_call_id() -> UUID:
    for _ in range(256):
        candidate = uuid4()
        if unambiguous_uuid(candidate):
            return candidate
    raise GateRejected(GateReason.LIMIT_EXCEEDED)


def new_web_steer_id() -> UUID:
    from app.agent_runtime.chat_steer_model_delivery import steer_message_id

    for _ in range(256):
        candidate = uuid4()
        if unambiguous_uuid(UUID(steer_message_id(candidate))):
            return candidate
    raise GateRejected(GateReason.LIMIT_EXCEEDED)


def new_inbox_id(*, steer: bool) -> UUID:
    try:
        return new_web_steer_id() if steer else new_model_call_id()
    except GateRejected as exc:
        if exc.reason != GateReason.LIMIT_EXCEEDED:
            raise
        raise AppError(
            code="INBOX_ID_UNAVAILABLE",
            message="지금은 메시지를 접수할 수 없습니다. 잠시 후 다시 시도해 주세요.",
            status=503,
            details={"retryable": True},
        ) from exc
