"""Issue runtime-owned identities that remain unambiguous at later privacy boundaries."""

import re
from uuid import UUID, uuid4

from app.conversation_gate.decisions import GateReason, GateRejected


def unambiguous_uuid(value: UUID) -> bool:
    # Count digits across UUID group separators as some local rules do.
    return re.search(r"[0-9]{5}", value.hex) is None


def new_model_call_id() -> UUID:
    for _ in range(256):
        candidate = uuid4()
        if unambiguous_uuid(candidate):
            return candidate
    raise GateRejected(GateReason.LIMIT_EXCEEDED)
