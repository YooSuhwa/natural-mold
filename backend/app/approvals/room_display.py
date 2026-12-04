"""Room inbox actions carry only the decisions admitted for that interrupt."""

from collections.abc import Collection
from typing import Any

from app.agent_runtime.protocol_redaction import REDACTED_SENSITIVE_FIELD


def room_action_metadata(allowed_decisions: Collection[str]) -> dict[str, Any]:
    return {
        "name": REDACTED_SENSITIVE_FIELD,
        "args": None,
        "description": None,
        "allowed_decisions": [kind for kind in ("approve", "reject") if kind in allowed_decisions],
    }
