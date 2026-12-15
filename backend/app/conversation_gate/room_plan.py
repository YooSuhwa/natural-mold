"""The text-only Room planner records checked task labels through its run journal."""

import re
from collections.abc import Mapping
from typing import Any, Literal

from langchain_core.tools import tool
from langgraph.checkpoint.serde.types import TASKS
from langgraph.types import Send
from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator

from app.conversation_gate.decisions import GateReason, GateRejected
from app.conversation_gate.ingress import inspect_text, is_private_egress_identifier
from app.conversation_gate.policy import Direction, GatePolicy
from app.conversation_gate.room_question_fields import room_question_runtime_enabled
from app.conversation_gate.stream_text import checked_message_text

ROOM_PLAN_TOOL = "write_todos"
ROOM_PLAN_SAVED = "Plan recorded."
ROOM_PLAN_COMPLETED = (
    "Checklist complete. Only your next final response will reach the requester. "
    "Send the complete deliverable now, even if you wrote it before this tool call. "
    "Follow the original format. Do not send just a completion note or commentary."
)


class RoomPlanItem(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    content: str = Field(min_length=1, max_length=500)
    status: Literal["pending", "in_progress", "completed"]

    @field_validator("content")
    @classmethod
    def checked_label(cls, value: str) -> str:
        if not value.strip() or "\0" in value:
            raise ValueError("invalid plan label")
        return value


class RoomPlanArgs(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    todos: list[RoomPlanItem] = Field(max_length=32)


@tool(ROOM_PLAN_TOOL, args_schema=RoomPlanArgs)
async def room_write_todos(todos: list[RoomPlanItem]) -> str:
    """Update a multi-step assignment's checklist. Skip for simple requests.

    Use concise labels, without the actual deliverable. Finish the checklist before
    writing your complete response in a separate final message without tool calls.
    """
    if todos and all(item.status == "completed" for item in todos):
        return ROOM_PLAN_COMPLETED
    return ROOM_PLAN_SAVED


def valid_plan_receipt(content: object, todos: list[RoomPlanItem]) -> bool:
    # Prior runs used the same fixed acknowledgment for all statuses.
    return content == ROOM_PLAN_SAVED or (
        content == ROOM_PLAN_COMPLETED
        and bool(todos)
        and all(item.status == "completed" for item in todos)
    )


def plan_args(value: object) -> list[RoomPlanItem]:
    try:
        return RoomPlanArgs.model_validate(value).todos
    except ValidationError:
        raise GateRejected(GateReason.UNSUPPORTED_FIELD) from None


def room_plan_bound(graph: Any) -> bool:
    nodes = getattr(graph, "nodes", None)
    tools = (
        getattr(getattr(nodes.get("tools"), "bound", None), "tools_by_name", None)
        if isinstance(nodes, Mapping)
        else None
    )
    return isinstance(tools, Mapping) and tools.get(ROOM_PLAN_TOOL) is room_write_todos


async def checked_plan_call(
    policy: GatePolicy, raw: object, *, direction: Direction
) -> dict[str, Any]:
    if (
        not room_question_runtime_enabled(policy)
        or not isinstance(raw, Mapping)
        or raw.keys() - {"name", "id", "args", "type"}
        or raw.get("name") != ROOM_PLAN_TOOL
        or raw.get("type", "tool_call") != "tool_call"
        or not isinstance(ident := raw.get("id"), str)
        or not re.fullmatch(r"[A-Za-z0-9_][A-Za-z0-9_.:-]{0,199}", ident)
    ):
        raise GateRejected(GateReason.UNSUPPORTED_FIELD)
    if is_private_egress_identifier(ident):
        raise GateRejected(GateReason.POLICY_BLOCKED)
    ident = await inspect_text(policy, ident, identifier="runtime", direction=direction)
    todos = []
    for item in plan_args(raw.get("args")):
        safe = await checked_message_text(policy, item.content, direction=direction)
        if not safe.strip() or len(safe) > 500:
            raise GateRejected(GateReason.POLICY_BLOCKED)
        todos.append({"content": safe, "status": item.status})
    return {"name": ROOM_PLAN_TOOL, "type": "tool_call", "id": ident, "args": {"todos": todos}}


def plan_channel(key: str, value: Any) -> bool:
    item = value[0] if type(value) is list and len(value) == 1 else value
    return (
        key == TASKS
        and isinstance(item, Send)
        and isinstance(item.arg, list)
        and any(
            isinstance(call, Mapping) and call.get("name") == ROOM_PLAN_TOOL for call in item.arg
        )
    )


async def checked_plan_channel(policy: GatePolicy, value: Any) -> Any:
    grouped = type(value) is list and len(value) == 1
    item = value[0] if grouped else value
    if (
        type(item) is not Send
        or item.node != "tools"
        or item.timeout is not None
        or type(item.arg) is not list
        or len(item.arg) != 1
    ):
        raise GateRejected(GateReason.UNSUPPORTED_FIELD)
    result = Send("tools", [await checked_plan_call(policy, item.arg[0], direction="egress")])
    return [result] if grouped else result
