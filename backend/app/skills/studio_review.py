"""Review eligibility shared by draft preparation and pre-approval checks."""

import json
from collections.abc import Sequence
from typing import Any

from langchain_core.messages import ToolMessage

COMPOSE_TOOL = "compose_studio_draft"


def review_withheld(key: str, history: Sequence[Any]) -> bool:
    for msg in reversed(history):
        if not isinstance(msg, ToolMessage) or msg.name != COMPOSE_TOOL:
            continue
        if msg.status != "success" or not isinstance(msg.content, str) or key not in msg.content:
            continue
        try:
            output = json.loads(msg.content)
        except (ValueError, RecursionError):
            continue
        if isinstance(output, dict) and output.get("draft") == key:
            return "next" in output and "command" not in output
    return False
