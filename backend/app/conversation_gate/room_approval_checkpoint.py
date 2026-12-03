"""Closed LangGraph shapes for the Room's configured, approval-only clock tool."""

from __future__ import annotations

import json
import re
from collections.abc import Mapping
from datetime import datetime, timedelta
from typing import Any, TypeGuard

from langgraph.checkpoint.serde.types import INTERRUPT, RESUME, TASKS
from langgraph.types import Interrupt, Send

from app.agent_runtime.temporal import build_temporal_context
from app.conversation_gate.decisions import GateReason, GateRejected
from app.conversation_gate.ingress import inspect_text, is_private_egress_identifier
from app.conversation_gate.policy import Direction, GatePolicy

_CLOCK = "current_datetime"
_MAX_CLOCK_RESULT_CHARS = 2048
_CALL_ID = re.compile(r"[A-Za-z0-9_][A-Za-z0-9_.:-]{0,199}")
_SLOT = re.compile(r"[0-9a-f]{32}")
_CLOCK_DESCRIPTION = "Tool execution requires approval\n\nTool: current_datetime\nArgs: {}"
_DATE_RANGES = ("today", "this_weekend", "next_week")
_CLOCK_FIELDS = {"now_iso", "date", "time", "weekday", "timezone", *_DATE_RANGES}
_RANGE_FIELDS = {
    "success",
    "label",
    "start_date",
    "end_date",
    "weekday_start",
    "weekday_end",
    "timezone",
    "reference_date",
    "reference_weekday",
}
_EDIT_CHANNEL = "hitl_edited_tool_calls"
_APPROVAL_NODES = {"GuardedApprovalMiddleware.after_model", "HumanInTheLoopMiddleware.after_model"}


def _invalid() -> GateRejected:
    return GateRejected(GateReason.UNSUPPORTED_FIELD)


def room_clock_policy_allows(policy: GatePolicy | None) -> bool:
    return bool(
        policy is not None
        and policy.surface == "room_text"
        and policy.mode in ("off", "observe")
        and not policy.minimums
        and not policy.prohibit_original
        and policy.required_detector == "common"
    )


def clock_checkpoint_enabled(graph: Any, policy: GatePolicy) -> bool:
    if (
        not room_clock_policy_allows(policy)
        or getattr(graph, "_moldy_room_datetime_approval", None) is not True
        or not isinstance(graph.nodes, Mapping)
        or _APPROVAL_NODES.isdisjoint(graph.nodes)
    ):
        return False
    from app.agent_runtime.room_clock_approval import is_room_clock_tool

    tool_node = getattr(graph.nodes.get("tools"), "bound", None)
    registered = getattr(tool_node, "tools_by_name", None)
    return isinstance(registered, Mapping) and is_room_clock_tool(registered.get(_CLOCK))


async def checked_room_clock_call(
    policy: GatePolicy, call: object, *, direction: Direction
) -> dict[str, Any]:
    if (
        not room_clock_policy_allows(policy)
        or not isinstance(call, Mapping)
        or set(call) - {"type", "name", "args", "id"}
        or call.get("type", "tool_call") != "tool_call"
        or call.get("name") != _CLOCK
        or call.get("args") != {}
    ):
        raise _invalid()
    ident = call.get("id")
    if not isinstance(ident, str) or not _CALL_ID.fullmatch(ident):
        raise _invalid()
    if is_private_egress_identifier(ident):
        raise GateRejected(GateReason.POLICY_BLOCKED)
    ident = await inspect_text(policy, ident, identifier="runtime", direction=direction)
    return {"name": _CLOCK, "args": {}, "id": ident, "type": "tool_call"}


def _distinct_values(pairs: list[tuple[str, object]]) -> dict[str, object]:
    result = dict(pairs)
    if len(result) != len(pairs):
        raise ValueError
    return result


def is_room_clock_rejection(text: object, call_id: object) -> bool:
    return (
        isinstance(call_id, str)
        and _CALL_ID.fullmatch(call_id) is not None
        and text
        == (
            f"User rejected the tool call for `current_datetime` with id {call_id}. "
            "The tool was not executed. Do not retry this tool call unless the user "
            "explicitly requests it."
        )
    )


async def checked_room_clock_result(
    policy: GatePolicy, text: object, *, direction: Direction, call_id: str | None = None
) -> str:
    """Permit the builtin result or the precise native rejection under the current policy."""
    if (
        not room_clock_policy_allows(policy)
        or not isinstance(text, str)
        or len(text) > _MAX_CLOCK_RESULT_CHARS
    ):
        raise _invalid()
    if call_id is not None and text.startswith("User rejected "):
        await checked_room_clock_call(
            policy, {"args": {}, "id": call_id, "name": _CLOCK}, direction=direction
        )
        if is_room_clock_rejection(text, call_id):
            return text
        raise _invalid()
    return canonical_room_clock_result(text)


def canonical_room_clock_result(text: object) -> str:
    """Only the successful return value of the registered builtin may enter its tool receipt."""
    if not isinstance(text, str) or len(text) > _MAX_CLOCK_RESULT_CHARS:
        raise _invalid()
    try:
        parsed = json.loads(text, object_pairs_hook=_distinct_values)
        if (
            not isinstance(parsed, dict)
            or parsed.keys() != _CLOCK_FIELDS
            or not isinstance(stamp := parsed["now_iso"], str)
            or any(
                not isinstance(parsed[key], dict) or parsed[key].keys() != _RANGE_FIELDS
                for key in _DATE_RANGES
            )
        ):
            raise ValueError
        current = datetime.fromisoformat(stamp)
        if current.utcoffset() != timedelta(hours=9):
            raise ValueError
        result = build_temporal_context(now=current)
        canonical = json.dumps(result, ensure_ascii=False)
        # The builtin itself serializes this exact tree. String equality also distinguishes
        # JSON booleans from numbers, catches duplicate keys and discards untrusted whitespace.
        if text != canonical:
            raise ValueError
    except (TypeError, ValueError, OverflowError, RecursionError):
        raise _invalid() from None
    return canonical


def checked_room_approval_payload(policy: GatePolicy, payload: object) -> dict[str, Any]:
    """Validate a persisted native batched HITL slot before offering it for approval."""
    if not room_clock_policy_allows(policy) or not isinstance(payload, Mapping):
        raise _invalid()
    expected = {
        "action_requests": [{"name": _CLOCK, "args": {}, "description": _CLOCK_DESCRIPTION}],
        "review_configs": [{"action_name": _CLOCK, "allowed_decisions": ["approve", "reject"]}],
    }
    if payload != expected:
        raise _invalid()
    return expected


def _is_clock_send(value: object) -> TypeGuard[Send]:
    return (
        type(value) is Send
        and type(value.arg) is list
        and len(value.arg) == 1
        and isinstance(value.arg[0], Mapping)
        and value.arg[0].get("name") == _CLOCK
    )


def clock_channel_kind(key: str, value: Any) -> bool:
    """Choose the validator. Intent markers never bypass its independent structural checks."""
    if key == _EDIT_CHANNEL:
        return True
    if key == TASKS:
        return _is_clock_send(value) or (
            type(value) is list and len(value) == 1 and _is_clock_send(value[0])
        )
    if not isinstance(value, (tuple, list)) or len(value) != 1:
        return False
    item = value[0]
    if key == INTERRUPT:
        return (
            type(item) is Interrupt
            and isinstance(item.value, Mapping)
            and "action_requests" in item.value
        )
    if key == RESUME and isinstance(item, Mapping):
        decisions = item.get("decisions")
        return (
            isinstance(decisions, list)
            and len(decisions) == 1
            and isinstance(decisions[0], Mapping)
            and decisions[0].get("type") in ("approve", "reject")
        )
    return False


async def checked_clock_channel(policy: GatePolicy, key: str, value: Any) -> Any:
    if not room_clock_policy_allows(policy):
        raise _invalid()
    if key == _EDIT_CHANNEL and type(value) is dict and not value:
        return {}
    if key == TASKS:
        listed = type(value) is list and len(value) == 1
        send = value[0] if listed else value
        if not _is_clock_send(send) or send.node != "tools" or send.timeout is not None:
            raise _invalid()
        checked = Send(
            "tools", [await checked_room_clock_call(policy, send.arg[0], direction="egress")]
        )
        return [checked] if listed else checked
    if type(value) not in (tuple, list) or len(value) != 1:
        raise _invalid()
    item = value[0]
    if key == INTERRUPT and type(item) is Interrupt and item.response_schema is None:
        if not isinstance(item.id, str) or not _SLOT.fullmatch(item.id):
            raise _invalid()
        return [Interrupt(value=checked_room_approval_payload(policy, item.value), id=item.id)]
    if key == RESUME and type(value) is list:
        for decision in ("approve", "reject"):
            expected = {"decisions": [{"type": decision}]}
            if item == expected:
                return [expected]
    raise _invalid()


def checked_room_approval_protocol(
    policy: GatePolicy, data: Mapping[str, Any], *, namespace: list[str]
) -> dict[str, Any]:
    ident = data.get("interrupt_id")
    payload = data.get("payload")
    if (
        namespace
        or set(data) != {"interrupt_id", "namespace", "payload"}
        or data.get("namespace") != []
        or not isinstance(ident, str)
        or not _SLOT.fullmatch(ident)
        or not isinstance(payload, Mapping)
        or payload.get("interrupt_id") != ident
    ):
        raise _invalid()
    checked = checked_room_approval_payload(
        policy, {k: v for k, v in payload.items() if k != "interrupt_id"}
    )
    return {"interrupt_id": ident, "namespace": [], "payload": checked}
