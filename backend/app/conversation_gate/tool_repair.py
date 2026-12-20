"""Store a framework tool repair as a checked replacement, never a public reply."""

from collections.abc import Mapping
from typing import Any

from langchain_core.messages import RemoveMessage, ToolMessage
from langgraph.graph.message import REMOVE_ALL_MESSAGES
from langgraph.types import Overwrite

from app.conversation_gate.decisions import GateReason, GateRejected

REPAIR_NODE = "PatchToolCallsMiddleware.before_agent"
_REPAIR_PATH = f"~__pregel_pull, {REPAIR_NODE}"


def repair_write(path: str, key: str, value: Any) -> Any:
    if not (key == "messages" and path == _REPAIR_PATH and type(value) is list and value):
        return value
    marker = value[0]
    if type(marker) is not RemoveMessage:
        return value
    if marker != RemoveMessage(id=REMOVE_ALL_MESSAGES) or not any(
        type(item) is ToolMessage and item.status == "error" for item in value[1:]
    ):
        raise GateRejected(GateReason.UNSUPPORTED_FIELD)
    return Overwrite(value[1:])


def is_reset(value: object) -> bool:
    return (
        isinstance(value, Mapping)
        and value.get("type") == "remove"
        and value.get("id") == REMOVE_ALL_MESSAGES
        and value.get("content") == ""
        and not value.get("additional_kwargs")
        and not value.get("response_metadata")
        and not any(key in value for key in ("role", "message_id", "event", "tool_calls"))
    )
