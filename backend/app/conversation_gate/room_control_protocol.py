"""Project registered Room controls into the private native run journal."""

import re
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

from langchain_core.messages import ToolMessage

from app.conversation_gate.decisions import GateReason, GateRejected
from app.conversation_gate.policy import GatePolicy
from app.conversation_gate.room_approval_checkpoint import (
    checked_room_approval_payload,
    checked_room_approval_protocol,
    clock_checkpoint_enabled,
    is_room_clock_rejection,
)
from app.conversation_gate.room_model_tools import checked_room_call, checked_room_tool_message
from app.conversation_gate.room_news_fields import ROOM_NEWS_TOOL, is_room_news_rejection
from app.conversation_gate.room_plan import ROOM_PLAN_TOOL, room_plan_bound
from app.conversation_gate.room_question_checkpoint import room_question_bound
from app.conversation_gate.room_question_fields import (
    checked_room_question_args,
    checked_room_question_interrupt,
    room_question_runtime_enabled,
)


@dataclass(frozen=True, slots=True)
class RoomControlBinding:
    names: frozenset[str]
    news_credential_id: str

    def __contains__(self, name: str) -> bool:
        return name in self.names


type RoomControls = RoomControlBinding | frozenset[str]


def bound_room_controls(graph: Any, policy: GatePolicy | None, enabled: bool) -> RoomControls:
    if not enabled or policy is None or not room_question_runtime_enabled(policy):
        return frozenset()
    names: set[str] = set()
    from app.agent_runtime.room_peer_tool import graph_peer_tool
    from app.conversation_gate.room_peer_fields import ROOM_PEER_TOOL

    if graph_peer_tool(graph, policy) is not None:
        names.add(ROOM_PEER_TOOL)
    if room_question_bound(graph):
        names.add("ask_user")
    if room_plan_bound(graph):
        names.add(ROOM_PLAN_TOOL)
    if clock_checkpoint_enabled(graph, policy):
        names.add("current_datetime")
    from app.conversation_gate.room_connection_checkpoint import room_news_bound

    news = room_news_bound(graph, policy)
    if news is not None and news.tenant_id == str(policy.tenant_id):
        from app.conversation_gate.room_news_approval import news_approval_checkpoint_enabled

        if news_approval_checkpoint_enabled(graph, policy):
            names.add(ROOM_NEWS_TOOL)
            return RoomControlBinding(frozenset(names), news.credential_id)
    return frozenset(names)


def _name(value: object, allowed: RoomControls) -> str:
    if (
        not isinstance(value, str)
        or value not in allowed
        or (value == ROOM_NEWS_TOOL and not isinstance(allowed, RoomControlBinding))
    ):
        raise GateRejected(GateReason.UNSUPPORTED_FIELD)
    return value


async def checked_control_call(
    policy: GatePolicy, raw: object, allowed: RoomControls
) -> dict[str, Any]:
    if not isinstance(raw, Mapping):
        raise GateRejected(GateReason.UNSUPPORTED_FIELD)
    _name(raw.get("name"), allowed)
    return await checked_room_call(policy, dict(raw), direction="egress")


async def check_control_output(
    policy: GatePolicy, source: Mapping[str, Any], allowed: RoomControls
) -> None:
    name = _name(source.get("name"), allowed)
    if (
        source.get("type") != "tool"
        or (source.get("artifact") is not None and name != ROOM_NEWS_TOOL)
        or not isinstance(call_id := source.get("tool_call_id"), str)
        or not isinstance(content := source.get("content"), str)
        or source.get("status", "success") not in ("success", "error")
    ):
        raise GateRejected(GateReason.UNSUPPORTED_FIELD)
    # Native LangGraph omits ToolMessage.status while serializing ordinary rejected calls.
    rejected = (
        name == "current_datetime"
        and is_room_clock_rejection(content, call_id)
        or name == ROOM_NEWS_TOOL
        and is_room_news_rejection(content, call_id)
    )
    await checked_room_tool_message(
        policy,
        ToolMessage(
            name=name,
            tool_call_id=call_id,
            content=content,
            status=source.get("status", "error" if rejected else "success"),
            artifact=source.get("artifact"),
        ),
        direction="egress",
    )


def _require(condition: bool) -> None:
    if not condition:
        raise GateRejected(GateReason.UNSUPPORTED_FIELD)


def _slot(value: object) -> str:
    if not isinstance(value, str) or not re.fullmatch(r"[0-9a-f]{32}", value):
        raise GateRejected(GateReason.UNSUPPORTED_FIELD)
    return value


def _connection_payload(
    policy: GatePolicy, value: object, allowed: RoomControls, slot_id: str
) -> None:
    from app.conversation_gate.room_connection_checkpoint import checked_room_connection_payload

    if not isinstance(allowed, RoomControlBinding) or ROOM_NEWS_TOOL not in allowed:
        raise GateRejected(GateReason.UNSUPPORTED_FIELD)
    payload = checked_room_connection_payload(
        policy, value, credential_id=allowed.news_credential_id
    )
    # Subsequent attempts have their own slot, retaining the guard's original request ID.
    _require((payload["attempt"] == 1) == (payload["auth_request_id"] == slot_id))


async def check_state_slots(policy: GatePolicy, slots: object, allowed: RoomControls) -> None:
    _require(room_question_runtime_enabled(policy))
    if not isinstance(slots, list) or len(slots) != 1 or not isinstance(slots[0], Mapping):
        raise GateRejected(GateReason.UNSUPPORTED_FIELD)
    slot = slots[0]
    _require(set(slot) <= {"id", "value", "ns"} and slot.get("ns", []) == [])
    ident = _slot(slot.get("id"))
    value = slot.get("value")
    if isinstance(value, Mapping) and value.get("type") == "room_peer_wait":
        from app.approvals.room_native_peer import peer_wait_receipt

        _name("ask_room_agent", allowed)
        _require(peer_wait_receipt(value) is not None or value == {"type": "room_peer_wait"})
    elif isinstance(value, Mapping) and value.get("type") == "auth_required":
        _connection_payload(policy, value, allowed, ident)
    elif isinstance(value, Mapping) and "action_requests" in value:
        actions = value["action_requests"]
        if (
            not isinstance(actions, list)
            or len(actions) != 1
            or not isinstance(actions[0], Mapping)
        ):
            raise GateRejected(GateReason.UNSUPPORTED_FIELD)
        if _name(actions[0].get("name"), allowed) == ROOM_NEWS_TOOL:
            from app.conversation_gate.room_news_approval import checked_news_approval

            await checked_news_approval(policy, value)
        else:
            _name("current_datetime", allowed)
            checked_room_approval_payload(policy, value)
    else:
        _name("ask_user", allowed)
        await checked_room_question_interrupt(policy, value, direction="egress")


async def control_requested(
    policy: GatePolicy, source: Mapping[str, Any], namespace: list[str], allowed: RoomControls
) -> dict[str, Any]:
    _require(room_question_runtime_enabled(policy))
    _require(not namespace and source.get("namespace") == [])
    _require(set(source) == {"interrupt_id", "namespace", "payload"})
    ident = _slot(source["interrupt_id"])
    payload = source["payload"]
    _require(isinstance(payload, Mapping))
    if payload.get("type") == "room_peer_wait":
        _name("ask_room_agent", allowed)
        _require(payload == {"type": "room_peer_wait", "interrupt_id": ident})
        return {"interrupt_id": ident, "namespace": [], "payload": {"type": "room_peer_wait"}}
    if payload.get("type") == "auth_required":
        _require(payload.get("interrupt_id") == ident)
        raw = {k: v for k, v in payload.items() if k != "interrupt_id"}
        _connection_payload(policy, raw, allowed, ident)
        return {"interrupt_id": ident, "payload": {"type": "auth_required"}, "namespace": []}
    actions = payload.get("action_requests")
    if not isinstance(actions, list) or len(actions) != 1 or not isinstance(actions[0], Mapping):
        raise GateRejected(GateReason.UNSUPPORTED_FIELD)
    name = _name(actions[0].get("name"), allowed)
    if name == ROOM_NEWS_TOOL:
        from app.conversation_gate.room_news_approval import checked_news_approval_protocol

        return await checked_news_approval_protocol(policy, source, namespace=namespace)
    if name == "current_datetime":
        return checked_room_approval_protocol(policy, source, namespace=namespace)
    # A real pending checkpoint is normalized by _interrupt_to_standard_chunk.
    # Its full, inspected question stays in the private checkpoint for the requester.
    _require(set(payload) == {"interrupt_id", "action_requests", "review_configs"})
    _require(payload["interrupt_id"] == ident)
    _require(
        payload["review_configs"] == [{"action_name": "ask_user", "allowed_decisions": ["respond"]}]
    )
    call = actions[0]
    _require(set(call) == {"id", "type", "name", "args"})
    _require(call["id"] == ident and call["name"] == "ask_user" and call["type"] == "tool_call")
    args = call["args"]
    _require(isinstance(args, Mapping) and set(args) == {"question", "options"})
    await checked_room_question_args(policy, args, direction="egress")
    return {"interrupt_id": ident, "payload": {"type": "ask_user"}, "namespace": []}


async def check_control_event(
    policy: GatePolicy, data: Mapping[str, Any], allowed: RoomControls
) -> None:
    phase = data.get("event")
    if phase == "tool-started" and set(data) == {"event", "tool_name", "tool_call_id", "input"}:
        await checked_control_call(
            policy,
            {"name": data["tool_name"], "id": data["tool_call_id"], "args": data["input"]},
            allowed,
        )
        return
    if phase == "tool-finished" and set(data) == {"event", "tool_call_id", "output"}:
        output = data["output"]
        if isinstance(output, Mapping) and output.get("tool_call_id") == data["tool_call_id"]:
            await check_control_output(policy, output, allowed)
            return
    raise GateRejected(GateReason.UNSUPPORTED_FIELD)
