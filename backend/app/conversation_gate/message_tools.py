"""Project observed calls to the identifiers needed for tool lifecycle events."""

from __future__ import annotations

import re
from collections.abc import Mapping

from app.conversation_gate.decisions import GateReason, GateRejected
from app.conversation_gate.ingress import inspect_text
from app.conversation_gate.policy import GatePolicy
from app.conversation_gate.room_control_protocol import RoomControls, checked_control_call

_CALL_ID = re.compile(r"[A-Za-z0-9_][A-Za-z0-9_.:-]{0,199}")
_TOOL_NAME = re.compile(r"[A-Za-z0-9_][A-Za-z0-9_.-]{0,127}")
_COMPLETE = ("tool_call", "server_tool_call")
_CHUNKS = ("tool_call_chunk", "server_tool_call_chunk")
_MAX_CALLS = 256


async def check_reference_ids(policy: GatePolicy, refs: Mapping[object, object]) -> None:
    if len(refs) > _MAX_CALLS:
        raise GateRejected(GateReason.LIMIT_EXCEEDED)
    for key in refs:
        if type(key) is not str or not _CALL_ID.fullmatch(key):
            raise GateRejected(GateReason.UNSUPPORTED_FIELD)
        if await inspect_text(policy, key, identifier="runtime", direction="egress") != key:
            raise GateRejected(GateReason.UNSUPPORTED_FIELD)


async def checked_tool_block(
    policy: GatePolicy, block: Mapping[str, object], *, delta: bool = False
) -> dict[str, str]:
    if policy.surface != "web_chat" and (
        policy.surface == "room_text"
        or policy.mode != "observe"
        or any(rule.direction == "egress" for rule in policy.minimums)
    ):
        raise GateRejected(GateReason.UNSUPPORTED_FIELD)
    kind = block.get("type")
    if not isinstance(kind, str) or (
        kind not in _COMPLETE and kind not in _CHUNKS and not (delta and kind == "tool-call-delta")
    ):
        raise GateRejected(GateReason.UNSUPPORTED_FIELD)
    result = {"type": kind}
    for key, pattern in (("id", _CALL_ID), ("name", _TOOL_NAME)):
        value = block.get(key)
        if kind not in _COMPLETE and (value is None or value == ""):
            continue
        if not isinstance(value, str) or not pattern.fullmatch(value):
            raise GateRejected(GateReason.UNSUPPORTED_FIELD)
        result[key] = await inspect_text(policy, value, identifier="runtime", direction="egress")
    return result


async def checked_message_tool_calls(
    policy: GatePolicy, calls: object, *, room_tools: RoomControls = frozenset()
) -> list[dict[str, str]]:
    if not isinstance(calls, list):
        raise GateRejected(GateReason.UNSUPPORTED_FIELD)
    if policy.surface == "room_text" and calls:
        if len(calls) != 1:
            raise GateRejected(GateReason.UNSUPPORTED_FIELD)
        call = await checked_control_call(policy, calls[0], room_tools)
        return [{"id": call["id"], "name": call["name"]}]
    if len(calls) > _MAX_CALLS:
        raise GateRejected(GateReason.LIMIT_EXCEEDED)
    names: dict[str, str] = {}
    for call in calls:
        if not isinstance(call, Mapping) or call.get("type", "tool_call") != "tool_call":
            raise GateRejected(GateReason.UNSUPPORTED_FIELD)
        checked = await checked_tool_block(
            policy, {"type": "tool_call", "id": call.get("id"), "name": call.get("name")}
        )
        call_id, name = checked["id"], checked["name"]
        if names.setdefault(call_id, name) != name:
            raise GateRejected(GateReason.UNSUPPORTED_FIELD)
    return [{"id": call_id, "name": name} for call_id, name in names.items()]
