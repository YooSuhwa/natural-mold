"""Public fields for non-message native events in an ordinary protected chat turn."""

from __future__ import annotations

import asyncio
from collections.abc import Mapping
from typing import Any, Final

from app.agent_runtime import event_names
from app.agent_runtime.ag_ui_v1_children import parent_call
from app.agent_runtime.protocol_events import StoredProtocolEvent
from app.agent_runtime.write_failure import native_unconfirmed_effect, native_write_failure
from app.conversation_gate.child_state import child_namespace
from app.conversation_gate.decisions import GateReason, GateRejected
from app.conversation_gate.history_ids import (
    checked_history_input_id,
    checked_saved_id,
    delegated_input_scope,
)
from app.conversation_gate.ingress import INSPECTION_TIMEOUT_SECONDS, inspect_text
from app.conversation_gate.message_usage import checked_usage_fields
from app.conversation_gate.model_messages import is_thinking
from app.conversation_gate.policy import GatePolicy
from app.conversation_gate.room_control_protocol import (
    RoomControls,
    check_control_event,
    check_control_output,
    check_state_slots,
    checked_control_call,
    control_requested,
)
from app.conversation_gate.stream_text import checked_prefix
from app.conversation_gate.tool_repair import REPAIR_NODE, is_reset
from app.conversation_gate.web_content import (
    checked_json,
    connection_ids,
    is_graph_interrupt_id,
)
from app.schemas.conversation_graph_input import STEER_INPUT_MARKER
from app.services.conversation_run_queue_payload import MAX_QUEUE_INPUT_BYTES

_MAX_ITEMS: Final = 1024
_MAX_COUNT: Final = (1 << 53) - 1
_COUNTS = ("prompt_tokens", "completion_tokens", "cache_creation_tokens", "cache_read_tokens")
_TIMING_AND_COST = ("estimated_cost", "ttft_ms", "generation_ms", "tokens_per_second")
_ROLES = {
    "ai": "ai",
    "assistant": "ai",
    "aimessage": "ai",
    "human": "human",
    "user": "human",
    "humanmessage": "human",
    "tool": "tool",
    "toolmessage": "tool",
    "system": "system",
    "systemmessage": "system",
}
_HELD_ANNOUNCEMENTS = (
    event_names.SUBAGENT_NAMES,
    event_names.SKILL_DRAFT,
    event_names.MEMORY_RECALLED,
    event_names.EXCLUDED_CAPABILITIES,
)


def _fields(value: object) -> Mapping[str, Any]:
    if not isinstance(value, Mapping):
        raise GateRejected(GateReason.UNSUPPORTED_FIELD)
    return value


def _items(value: object) -> list[Any]:
    if not isinstance(value, list):
        raise GateRejected(GateReason.UNSUPPORTED_FIELD)
    if len(value) > _MAX_ITEMS:
        raise GateRejected(GateReason.LIMIT_EXCEEDED)
    return value


async def _identifier(policy: GatePolicy, value: object, *, runtime: bool = False) -> str:
    if not isinstance(value, str) or not 0 < len(value) <= 255:
        raise GateRejected(GateReason.UNSUPPORTED_FIELD)
    return await inspect_text(
        policy, value, identifier="runtime" if runtime else True, direction="egress"
    )


async def _saved_call_id(policy: GatePolicy, value: object) -> str:
    if not isinstance(value, str) or not 0 < len(value) <= 255:
        raise GateRejected(GateReason.UNSUPPORTED_FIELD)
    return await checked_saved_id(policy, value, direction="egress", tool=True)


def _call_id(block: Mapping[str, Any]) -> object:
    """The call a saved answer's block repeats, in LangChain's form or its provider's own."""
    match block.get("type"):
        case "tool_call" | "tool_use":
            return block.get("id")
        case "function_call":
            return block.get("call_id")
    return None


async def _state_message(
    raw: object, policy: GatePolicy, room_tools: RoomControls
) -> dict[str, Any]:
    source = _fields(raw)
    role = source.get("type") or source.get("role")
    if not isinstance(role, str) or (kind := _ROLES.get(role.lower())) is None:
        raise GateRejected(GateReason.UNSUPPORTED_FIELD)
    if policy.surface == "room_text":
        if kind == "tool":
            await check_control_output(policy, source, room_tools)
        if calls := source.get("tool_calls"):
            if kind != "ai" or not isinstance(calls, list) or len(calls) != 1:
                raise GateRejected(GateReason.UNSUPPORTED_FIELD)
            await checked_control_call(policy, calls[0], room_tools)
    result: dict[str, Any] = {"type": kind}
    if source.get("id") is not None:
        ident = source["id"]
        if kind == "system" or not isinstance(ident, str) or not 0 < len(ident) <= 255:
            result["id"] = await _identifier(policy, ident)
        elif kind == "human":
            result["id"] = await checked_history_input_id(policy, ident, direction="egress")
        else:
            result["id"] = await checked_saved_id(
                policy, ident, direction="egress", tool=kind == "tool"
            )
    if kind == "tool":
        result["tool_call_id"] = await _saved_call_id(policy, source.get("tool_call_id"))
    if kind not in ("human", "ai"):
        return result

    metadata = source.get("response_metadata")
    if (
        kind == "human"
        and isinstance(metadata, Mapping)
        and metadata.get(STEER_INPUT_MARKER) is True
    ):
        result["response_metadata"] = {STEER_INPUT_MARKER: True}
    if kind == "ai":
        result.update(await checked_usage_fields(policy, source))
    calls = _items(source.get("tool_calls", []))
    call_ids = [await _saved_call_id(policy, _fields(call).get("id")) for call in calls]
    if call_ids:
        result["tool_calls"] = [{"id": call_id} for call_id in call_ids]

    content = source.get("content", "")
    if isinstance(content, list):
        text_parts: list[str] = []
        tool_blocks = []
        length = 0
        for item in _items(content):
            if isinstance(item, str):
                part = item
            else:
                block = _fields(item)
                if kind == "ai" and is_thinking(block):
                    continue
                if (call_id := _call_id(block)) in call_ids:
                    tool_blocks.append({"type": "tool_call", "id": call_id})
                    continue
                if block.get("type") != "text" or not isinstance(block.get("text"), str):
                    raise GateRejected(GateReason.UNSUPPORTED_FIELD)
                part = block["text"]
            length += len(part)
            if length > MAX_QUEUE_INPUT_BYTES:
                raise GateRejected(GateReason.LIMIT_EXCEEDED)
            text_parts.append(part)
        if tool_blocks and not any(text_parts):
            result["content"] = tool_blocks
            return result
        content = "".join(text_parts)
    if not isinstance(content, str):
        raise GateRejected(GateReason.UNSUPPORTED_FIELD)
    try:
        if len(content) > MAX_QUEUE_INPUT_BYTES or len(content.encode()) > MAX_QUEUE_INPUT_BYTES:
            raise GateRejected(GateReason.LIMIT_EXCEEDED)
    except UnicodeEncodeError:
        raise GateRejected(GateReason.UNSUPPORTED_FIELD) from None
    result["content"] = await checked_prefix(policy, content, "", final=True)
    return result


async def _web_slot(policy: GatePolicy, slot: Any) -> Any:
    if (
        not isinstance(slot, dict)
        or "value" not in slot
        or not is_graph_interrupt_id(slot.get("id"))
    ):
        return await checked_json(policy, slot, direction="egress", depth=1)
    fields = {key: value for key, value in slot.items() if key != "id"}
    ids = {"value": connection_ids(slot["value"])}
    checked = await checked_json(policy, fields, direction="egress", depth=1, ids=ids)
    return {"id": slot["id"], **checked}


async def _web_request(policy: GatePolicy, ident: str, payload: Any) -> dict[str, Any]:
    graph_slot = is_graph_interrupt_id(ident)
    if not graph_slot:
        ident = await _identifier(policy, ident, runtime=True)
    if graph_slot and isinstance(payload, dict) and payload.get("interrupt_id") == ident:
        fields = {key: value for key, value in payload.items() if key != "interrupt_id"}
        match fields.get("action_requests"):
            case [{"name": "ask_user", "type": "tool_call", "id": call_id} as call] if (
                call_id == ident
            ):
                fields["action_requests"] = [
                    {key: value for key, value in call.items() if key != "id"}
                ]
                checked = await checked_json(policy, fields, direction="egress")
                checked["action_requests"][0]["id"] = ident
            case _:
                checked = await checked_json(
                    policy, fields, direction="egress", ids=connection_ids(fields)
                )
        checked["interrupt_id"] = ident
    else:
        checked = await checked_json(
            policy, payload, direction="egress", ids=connection_ids(payload)
        )
    return {"namespace": [], "interrupt_id": ident, "payload": checked}


async def _state(
    source: Mapping[str, Any], policy: GatePolicy, room_tools: RoomControls
) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for field in ("__interrupt__", "interrupts"):
        if slots := source.get(field):
            if policy.surface == "web_chat":
                result[field] = [await _web_slot(policy, slot) for slot in _items(slots)]
            else:
                await check_state_slots(policy, slots, room_tools)
    if "messages" in source:
        result["messages"] = [
            await _state_message(message, policy, room_tools)
            for message in _items(source["messages"])
        ]
    if policy.surface == "web_chat" and source.get("todos"):
        result["todos"] = await checked_json(policy, _items(source["todos"]), direction="egress")
    for field in ("__interrupt__", "todos", "files", "artifacts", "async_tasks", "tasks"):
        if field in source and source[field] in ([], {}):
            result[field] = [] if isinstance(source[field], list) else {}
    return result


async def _updates(
    data: Mapping[str, Any], policy: GatePolicy, room_tools: RoomControls
) -> dict[str, Any]:
    if "messages" in data or "__interrupt__" in data or "interrupts" in data:
        return await _state(data, policy, room_tools)
    if "values" in data:
        return {"values": await _state(_fields(data["values"]), policy, room_tools)}
    if len(data) > _MAX_ITEMS:
        raise GateRejected(GateReason.LIMIT_EXCEEDED)
    result: dict[str, Any] = {}
    for index, update in enumerate(data.values()):
        if isinstance(update, Mapping) and (state := await _state(update, policy, room_tools)):
            result[str(index)] = state
    return result


async def _usage(data: object, policy: GatePolicy, run_id: str) -> dict[str, Any]:
    source = _fields(data)
    if source.get("run_id") != run_id:
        raise GateRejected(GateReason.UNSUPPORTED_FIELD)
    result: dict[str, Any] = {"run_id": run_id}
    for field in _COUNTS:
        value = source.get(field)
        if type(value) is not int or not 0 <= value <= _MAX_COUNT:
            raise GateRejected(GateReason.UNSUPPORTED_FIELD)
        result[field] = value
    for field in _TIMING_AND_COST:
        if field in source:
            value = source[field]
            if type(value) not in (int, float) or not 0 <= value <= _MAX_COUNT:
                raise GateRejected(GateReason.UNSUPPORTED_FIELD)
            result[field] = value
    if "assistant_msg_id" in source:
        result["assistant_msg_id"] = await _identifier(
            policy, source["assistant_msg_id"], runtime=True
        )
    return {"name": "usage", "payload": result}


async def _tool(data: Mapping[str, Any], policy: GatePolicy) -> dict[str, Any]:
    phase = data.get("event")
    if phase == "tool-error" and policy.surface == "web_chat":
        failure: dict[str, Any] = {
            "event": phase,
            "tool_call_id": await _identifier(policy, data.get("tool_call_id")),
            "message": "",
        }
        if native_unconfirmed_effect(data):
            failure["moldy_unconfirmed_effect"] = True
        elif outcome := native_write_failure(data):
            failure["moldy_write_failure"] = outcome
        return failure
    if phase not in ("tool-started", "tool-finished"):
        raise GateRejected(GateReason.UNSUPPORTED_FIELD)
    result: dict[str, Any] = {
        "event": phase,
        "tool_call_id": await _identifier(policy, data.get("tool_call_id")),
    }
    name = data.get("name") or data.get("tool_name")
    if name is not None:
        result["name"] = await _identifier(policy, name)
    if phase == "tool-started":
        result["args"] = {}
    else:
        result["content"] = ""
        status = data.get("status")
        output = data.get("output")
        if (
            isinstance(output, Mapping)
            and output.get("tool_call_id") == result["tool_call_id"]
            and output.get("status") == "error"
        ):
            status = "error"
        if status in ("complete", "error", "success"):
            result["status"] = status
    return result


def _fixed_error(value: object) -> dict[str, str]:
    if isinstance(value, Mapping) and isinstance(code := value.get("code"), str):
        try:
            reason = GateReason(code)
        except ValueError:
            pass
        else:
            return {"code": reason.value, "message": GateRejected(reason).message}
    return {"message": "응답 생성 중 오류가 발생했습니다."}


async def _project(
    event: StoredProtocolEvent, policy: GatePolicy, room_tools: RoomControls
) -> list[StoredProtocolEvent]:
    method = event["method"]
    if method in ("metadata", "checkpoints", "tasks"):
        return []
    data = _fields(event["data"])
    result: dict[str, Any]
    if method == "values":
        result = await _state(data, policy, room_tools)
    elif method == "updates":
        if policy.surface == "web_chat" and data.keys() == {REPAIR_NODE}:
            repair = _fields(data[REPAIR_NODE])
            if (
                repair.keys() == {"messages"}
                and (rows := _items(repair["messages"]))
                and is_reset(rows[0])
            ):
                await _state({"messages": rows[1:]}, policy, room_tools)
                return []
        result = await _updates(data, policy, room_tools)
    elif method == "custom" and data.get("name") == "usage":
        result = await _usage(data.get("payload"), policy, event["run_id"])
    elif method == "custom" and data.get("name") in _HELD_ANNOUNCEMENTS:
        return []
    elif method == "input.requested" and policy.surface == "web_chat":
        from app.agent_runtime.protocol_events import protocol_interrupts_from_event

        slots = protocol_interrupts_from_event(event)
        if not slots:
            return []
        [slot] = slots
        namespace = child_namespace(slot["ns"])
        if event["namespace"] not in ([], namespace):
            raise GateRejected(GateReason.UNSUPPORTED_FIELD)
        result = await _web_request(policy, slot["id"], slot["value"])
        result["namespace"] = namespace
    elif method == "input.requested" and policy.surface == "room_text":
        result = await control_requested(policy, data, event["namespace"], room_tools)
    elif method == "tools":
        if policy.surface == "room_text":
            await check_control_event(policy, data, room_tools)
            return []
        result = await _tool(data, policy)
    elif method == "error":
        result = _fixed_error(data)
    elif method == "lifecycle":
        status = data.get("event")
        if status not in ("running", "started", "completed", "failed", "interrupted", "canceled"):
            raise GateRejected(GateReason.UNSUPPORTED_FIELD)
        result = {"event": status}
        if data.get("namespace"):
            if policy.surface != "web_chat":
                raise GateRejected(GateReason.UNSUPPORTED_FIELD)
            result["namespace"] = child_namespace(data["namespace"])
            if (call_id := parent_call(data)) is not None:
                call_id = await _identifier(policy, call_id, runtime=True)
                result["cause"] = {"type": "toolCall", "tool_call_id": call_id}
        if status == "failed":
            result["error"] = _fixed_error(data.get("error"))
    else:
        raise GateRejected(GateReason.UNSUPPORTED_FIELD)
    return [{**event, "data": result}]


async def protect_native_fields(
    event: StoredProtocolEvent, policy: GatePolicy, *, room_tools: RoomControls = frozenset()
) -> list[StoredProtocolEvent]:
    """Project only reviewed fields. The caller authenticates the run and envelope."""
    try:
        async with asyncio.timeout(INSPECTION_TIMEOUT_SECONDS):
            with delegated_input_scope(bool(event["namespace"])):
                return await _project(event, policy, room_tools)
    except TimeoutError:
        raise GateRejected(GateReason.TIMEOUT) from None
